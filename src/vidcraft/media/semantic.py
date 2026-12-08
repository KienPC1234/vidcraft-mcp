"""Optional semantic footage search (P3 extra, never a default dependency)."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

import numpy as np

from vidcraft.domain.errors import DomainError, err
from vidcraft.settings import Settings
from vidcraft.storage.jobs import JobContext

INDEX_PER_CALL_CAP = 2
INDEX_FRAMES = 8
INDEX_VERSION = 2


def _cached_clip_path() -> Path | None:
    """Locate the checkpoint `vidcraft models fetch --clip` already wrote.

    Read-only lookup in the Hugging Face cache: no network, no implicit
    download. Without this, a successful explicit fetch still required the
    user to set VID_CRAFT_CLIP by hand.
    """
    try:
        from huggingface_hub import try_to_load_from_cache

        from vidcraft.media.fetch import CLIP_FILE, CLIP_REPO

        got = try_to_load_from_cache(CLIP_REPO, CLIP_FILE)
        if isinstance(got, str) and Path(got).exists():
            return Path(got)
    except Exception:  # noqa: BLE001 — no hub extra/cache means "not fetched"
        return None
    return None


def _resolve_clip_path(model: str | None) -> Path | None:
    """Explicit model/env wins; otherwise the fetched cache; else None."""
    want = (model or os.environ.get("VID_CRAFT_CLIP", "")).strip()
    if want:
        return Path(want).expanduser()
    return _cached_clip_path()


def _load_model(s: Settings, model: str | None, device: str | None = None):
    """Legacy entry point: default architecture, registry-resolved backend.

    Kept for tests and ad-hoc callers; embed_asset/search go through the
    registry with full EmbedOptions instead.
    """
    from vidcraft.ai.registry import registry as _reg

    opts, _preset = _embed_opts(model=model, device=device)
    backend = _reg.resolve("embedding", opts.backend)
    return backend.handler.load(s, opts)


def _model_key(s: Settings, model: str | None, backend_name: str = "open-clip",
               opts: Any = None) -> str:
    """Cache key: backend + arch + checkpoint (or tag) — never just the bytes.

    Extra args are optional so existing callers keep working; new paths pass
    the resolved backend and options so a different custom model can never
    collide with (or read) vectors from another embedding space.
    """
    if opts is not None:
        arch = str(getattr(opts, "arch", "") or "ViT-B-32")
        tag = str(getattr(opts, "pretrained", "") or "")
        source = getattr(opts, "model", "") or model or ""
        pt = (_local_checkpoint(arch, source, tag) if backend_name == "open-clip"
              else Path(source).expanduser() if source else None)
        identity = str(pt or source or tag or "default")
        if pt is not None and pt.is_file():
            stat = pt.stat()
            identity = f"{pt.resolve()}:{stat.st_size}:{stat.st_mtime_ns}"
        return f"{backend_name}::{arch}::{tag}::{identity}::{opts.image_size}"
    pt = _resolve_clip_path(model)
    return (f"{backend_name}::ViT-B-32::{pt}"
            if pt is not None else f"{backend_name}::ViT-B-32::default")


def _pick_device(prefer: str | None, torch) -> str:
    """auto|cpu|cuda. cuda without a torch-visible GPU fails loudly."""
    want = (prefer or "auto").strip().lower()
    if want not in ("auto", "cpu", "cuda"):
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", "device must be auto|cpu|cuda",
                   location={"device": prefer})
    if want == "cpu":
        return "cpu"
    has_cuda = False
    try:
        has_cuda = bool(torch is not None and torch.cuda.is_available())
    except Exception:  # noqa: BLE001
        has_cuda = False
    if has_cuda:
        return "cuda"
    # Apple Silicon without CUDA: MPS when torch was built with it.
    try:
        _mps = getattr(getattr(torch, "backends", None), "mps", None)
        if want == "auto" and _mps is not None and _mps.is_available():
            return "mps"
    except Exception:  # noqa: BLE001
        pass
    if want == "cuda":
        from vidcraft.domain.errors import err as _err

        raise _err("NO_CUDA", "device=cuda but torch sees no CUDA GPU; "
                              "use device=cpu (works everywhere)",
                   location={"device": prefer}, recoverable=True)
    return "cpu"


def embedding_path(s: Settings, project_id: str, asset_id: str) -> Path:
    return s.project_dir(project_id) / "meta" / "embeddings" / f"{asset_id}.npz"


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    """Pure cosine similarity; unit-tested without torch."""
    a = np.asarray(a, dtype=np.float64).ravel()
    b = np.asarray(b, dtype=np.float64).ravel()
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denom <= 0:
        return 0.0
    return float(np.dot(a, b) / denom)


def _embed_opts(*, model: str | None = None, device: str | None = None,
                arch: str | None = None, pretrained: str | None = None,
                frames: int | None = None, batch_size: int | None = None,
                normalize: bool | None = None) -> Any:
    """Typed EmbedOptions, preset names resolved first (see _stt_opts)."""
    from vidcraft.ai import EmbedOptions
    from vidcraft.ai import models as _models

    preset, model_arg = _models.resolve_for("embedding", (model or "").strip())
    base: dict[str, Any] = {"backend": "auto", "model": model_arg,
                            "device": device or "auto",
                            "arch": arch or "ViT-B-32"}
    if preset is not None:
        base["backend"] = preset.backend or "auto"
        base["device"] = device if device and device != "auto" else preset.device
        base["arch"] = preset.arch or "ViT-B-32"
        base["pretrained"] = preset.pretrained or ""
        if preset.pretrained:
            base["model"] = preset.path
        base.update(dict(preset.options or {}))
    if arch is not None:
        base["arch"] = arch
    if pretrained is not None:
        base["pretrained"] = pretrained
    if frames is not None:
        base["frames_per_video"] = frames
    if batch_size is not None:
        base["batch_size"] = batch_size
    if normalize is not None:
        base["normalize"] = normalize
    try:
        return EmbedOptions(**base), preset
    except Exception as e:  # noqa: BLE001
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", f"bad embedding options: {e}",
                   location={"model": model, "device": device}) from e


def _local_checkpoint(arch: str, model: str, tag: str) -> Path | None:
    if model:
        return Path(model).expanduser()
    if not tag:
        return _resolve_clip_path(None)
    path = Path(tag).expanduser()
    if path.is_file():
        return path
    try:
        import open_clip
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return None
    config = open_clip.get_pretrained_cfg(arch, tag) or {}
    ref = config.get("hf_hub", "")
    if "/" in ref:
        repo, filename = ref.rsplit("/", 1)
        for name in ([filename] if filename else
                     ["open_clip_model.safetensors", "open_clip_pytorch_model.bin"]):
            cached = try_to_load_from_cache(repo, name)
            if isinstance(cached, str) and Path(cached).is_file():
                return Path(cached)
    return None


def run_load(s: Settings, opts: Any):
    """Load the open_clip bundle: (clip, preprocess, tokenizer, device, ref).

    Checkpoint source order: opts.model as a path, opts.pretrained as a
    cached tag, `VID_CRAFT_CLIP`, then the HF cache written by `models fetch`.
    Custom local models change arch + weights; the cache ref records both so
    vectors never silently mix spaces.
    """
    try:
        import open_clip  # noqa: F401
        import torch  # noqa: F401
    except ImportError as e:
        from vidcraft.domain.errors import err as _err

        raise _err("NEEDS_EXTRA", "Semantic search needs the optional vision extra "
                                  "(uv sync --extra vision); keyword search always works",
                   location={}, recoverable=True,
                   suggestions=[{"hint": "uv sync --extra vision, then retry"}]) from e
    import open_clip
    import torch

    dev = _pick_device(getattr(opts, "device", None), torch)
    arch = str(getattr(opts, "arch", "") or "ViT-B-32")
    model_arg = str(getattr(opts, "model", "") or "")
    pretrained = str(getattr(opts, "pretrained", "") or "")
    config = open_clip.get_model_config(arch) if ":" not in arch else None
    text_cfg = (config or {}).get("text_cfg", {})
    if not config or text_cfg.get("hf_tokenizer_name") or text_cfg.get("hf_model_name"):
        raise err("UNSUPPORTED", "Use a built-in OpenCLIP architecture with a local tokenizer",
                  location={"arch": arch})
    pt = _local_checkpoint(arch, model_arg, pretrained)
    if pt is None or not pt.is_file():
        from vidcraft.domain.errors import err as _err

        raise _err("NEEDS_MODEL", "CLIP needs a local .pt checkpoint; VIDCraft never "
                                  "downloads weights implicitly",
                   location={"model": model_arg}, recoverable=True,
                   suggestions=[{"hint": "explicit opt-in fetch: "
                                         "vidcraft models fetch --clip "
                                         "(or set VID_CRAFT_CLIP=/path/to/open_clip_model.pt)"}])
    size = int(opts.image_size or 0)
    if size > 768:
        raise err("SCHEMA", "OpenCLIP image_size must be at most 768")
    cfg = (open_clip.get_pretrained_cfg(arch, pretrained) or {}) if pretrained else {}
    clip, _, preprocess = open_clip.create_model_and_transforms(
        arch, pretrained=str(pt), device=dev, pretrained_image=False,
        force_image_size=size or None, weights_only=True,
        **{f"image_{k}": cfg[k] for k in ("mean", "std", "interpolation", "resize_mode")
           if k in cfg})
    ref = f"{arch}::{pt}@{dev}"
    clip.eval()
    tokenizer = open_clip.get_tokenizer(arch)
    return clip, preprocess, tokenizer, dev, ref


def run_encode_images(bundle: Any, images: list, opts: Any) -> list:
    """Batch-encode RGB images (PIL or arrays) to unit vectors."""
    import numpy as np
    import torch

    clip, preprocess, _tok, device, _ref = bundle
    import PIL.Image

    batch = max(1, int(getattr(opts, "batch_size", 16) or 16))
    normalize = bool(getattr(opts, "normalize", True))
    vecs: list = []
    with torch.inference_mode():
        for i in range(0, len(images), batch):
            tensors = []
            for im in images[i:i + batch]:
                if not isinstance(im, PIL.Image.Image):
                    im = PIL.Image.fromarray(np.asarray(im)[..., ::-1]
                                             if np.asarray(im).ndim == 3
                                             else np.asarray(im)).convert("RGB")
                else:
                    im = im.convert("RGB")
                tensors.append(preprocess(im))
            encoded = clip.encode_image(torch.stack(tensors).to(device)).float()
            if normalize:
                encoded = torch.nn.functional.normalize(encoded, dim=-1)
            vecs.extend(encoded.cpu().numpy())
    return vecs


def run_encode_text(bundle: Any, text: str, opts: Any):
    """Encode one query string to a unit vector (numpy float32)."""
    import numpy as np
    import torch

    clip, _pre, tokenizer, device, _ref = bundle
    with torch.no_grad():
        t = tokenizer([text]).to(device)
        v = clip.encode_text(t).float().cpu().numpy().ravel()
        nrm = float(np.linalg.norm(v))
        if getattr(opts, "normalize", True) and nrm > 0:
            v = v / nrm
        return v.astype(np.float32)


def _index_key(model_key: str, opts: Any) -> str:
    return f"{INDEX_VERSION}|{model_key}|{opts.frames_per_video}|{opts.image_size}|{opts.normalize}"


def _source_signature(src: Path, info: dict) -> str:
    stat = src.stat()
    return f"{info.get('sha256', '')}|{stat.st_size}|{stat.st_mtime_ns}"


def _cached_vectors(out: Path, signature: str, index_key: str) -> tuple | None:
    try:
        with np.load(out, allow_pickle=False) as data:
            if str(data["source"]) == signature and str(data["index"]) == index_key:
                vectors, times = data["vectors"], data["times_ms"]
                if (vectors.ndim == 2 and vectors.shape[0] == len(times) > 0
                        and times.ndim == 1 and np.isfinite(vectors).all()):
                    return vectors, times, int(data["duration_ms"])
    except (OSError, KeyError, ValueError, TypeError, EOFError):
        pass
    return None


def _index_asset(s: Settings, project_id: str, asset_id: str, info: dict,
                 src: Path, signature: str, index_key: str,
                 backend: Any, bundle: Any, opts: Any) -> tuple:
    from PIL import Image

    from vidcraft.media.probe import probe
    from vidcraft.render.frames import grab_samples
    from vidcraft.storage.store import sha256_file

    if not info.get("rel") and info.get("sha256") and sha256_file(src) != info["sha256"]:
        raise err("CONFLICT", "Linked media differs from the ingested source",
                  location={"asset_id": asset_id},
                  suggestions=[{"action": "project_maintain(relink)"}])
    duration_ms = 0
    images: list[Image.Image | np.ndarray]
    if info["kind"] == "image":
        with Image.open(src) as im:
            im.thumbnail((768, 768))
            images = [im.convert("RGB")]
        times = [0]
    else:
        duration_ms = round(float(probe(s, src).get("duration", 0) or 0) * 1000)
        if duration_ms <= 0:
            raise err("MEDIA", "Asset has no decodable duration", location={"asset_id": asset_id})
        n = opts.frames_per_video
        requests = [duration_ms * (i + 0.5) / n / 1000 for i in range(n)]
        samples = grab_samples(src, requests, max_edge=768)
        times = [round(requests[i] * 1000) for i, _ in samples]
        images = [g for _, g in samples]
    if not images:
        raise err("MEDIA", "Asset has no decodable frames", location={"asset_id": asset_id})
    vectors = np.asarray(backend.handler.encode_images(bundle, images, opts), dtype=np.float32)
    if vectors.ndim != 2 or len(vectors) != len(times) or not np.isfinite(vectors).all():
        raise err("MEDIA", "Embedding backend returned invalid frame vectors",
                  location={"asset_id": asset_id})
    if _source_signature(src, info) != signature:
        raise err("CONFLICT", "Media changed while indexing", location={"asset_id": asset_id})
    out = embedding_path(s, project_id, asset_id)
    out.parent.mkdir(parents=True, exist_ok=True)
    offsets = np.asarray(times, dtype=np.int64)
    with tempfile.NamedTemporaryFile(dir=out.parent, delete=False) as temp:
        tmp = Path(temp.name)
    try:
        with tmp.open("wb") as stream:
            np.savez_compressed(stream, vectors=vectors, times_ms=offsets, duration_ms=duration_ms,
                                source=signature, index=index_key)
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)
    return vectors, offsets, duration_ms


def _index_source(s: Settings, project_id: str, asset_id: str, info: dict) -> Path:
    from vidcraft.app.assets import _resolve_asset
    from vidcraft.settings import is_path_allowed

    if info.get("kind") not in ("image", "video"):
        raise err("SCHEMA", "Semantic search indexes images and video", location={"asset_id": asset_id})
    src = _resolve_asset(s, project_id, info).resolve()
    if not is_path_allowed(s, src):
        raise err("POLICY", "Media is outside approved roots", location={"asset_id": asset_id})
    if not src.is_file():
        raise err("ASSET_OFFLINE", "Media is offline", location={"asset_id": asset_id})
    return src


def embed_asset(s: Settings, project_id: str, asset_id: str,
                model: str | None = None, n: int = INDEX_FRAMES,
                device: str | None = None, arch: str | None = None,
                batch_size: int | None = None,
                normalize: bool | None = None) -> dict:
    """Index sampled frame vectors for one asset."""
    from vidcraft.ai.registry import registry
    from vidcraft.app.assets import get_assets_manifest
    from vidcraft.media import model_cache

    info = get_assets_manifest(s, project_id).get(asset_id)
    if info is None:
        raise err("NOT_FOUND", "Asset is not ingested", location={"asset_id": asset_id})
    src = _index_source(s, project_id, asset_id, info)
    opts, _ = _embed_opts(model=model, device=device, arch=arch, frames=n,
                          batch_size=batch_size, normalize=normalize)
    backend = registry.resolve("embedding", opts.backend)
    model_key = _model_key(s, None, backend.name, opts)
    index_key = _index_key(model_key, opts)
    signature = _source_signature(src, info)
    result = _cached_vectors(embedding_path(s, project_id, asset_id), signature, index_key)
    if result is not None:
        return {"asset_id": asset_id, "cached": True, "model": model_key, "frames": len(result[1])}
    bundle = model_cache.get_or_load(("embed", model_key, opts.device),
                                     lambda: backend.handler.load(s, opts))
    _, times, _ = _index_asset(s, project_id, asset_id, info, src, signature, index_key,
                               backend, bundle, opts)
    ref = str(bundle[4]) if isinstance(bundle, tuple) and len(bundle) > 4 else model_key
    return {"asset_id": asset_id, "cached": False, "model": ref, "frames": len(times)}


def search(s: Settings, project_id: str, query: str,
           model: str | None = None, limit: int = 10,
           device: str | None = None, arch: str | None = None,
           *, asset_id: str = "", frames_per_video: int | None = None,
           ctx: JobContext | None = None) -> dict:
    """Rank assets by the best matching sample and return a source review range."""
    from vidcraft.ai.registry import registry
    from vidcraft.app.assets import get_assets_manifest
    from vidcraft.media import model_cache

    if not query.strip():
        raise err("SCHEMA", "Semantic search needs a non-empty query")
    manifest = get_assets_manifest(s, project_id)
    if asset_id:
        if asset_id not in manifest:
            raise err("NOT_FOUND", "Asset is not ingested", location={"asset_id": asset_id})
        _index_source(s, project_id, asset_id, manifest[asset_id])
        manifest = {asset_id: manifest[asset_id]}
    visual = [(aid, info) for aid, info in manifest.items() if info.get("kind") in ("image", "video")]
    opts, _ = _embed_opts(model=model, device=device, arch=arch, frames=frames_per_video)
    backend = registry.resolve("embedding", opts.backend)
    model_key = _model_key(s, None, backend.name, opts)
    index_key = _index_key(model_key, opts)
    if ctx is not None:
        ctx.progress("loading_embedding_model", 0, 1)
    bundle = model_cache.get_or_load(("embed", model_key, opts.device),
                                     lambda: backend.handler.load(s, opts))
    q = np.asarray(backend.handler.encode_text(bundle, query, opts), dtype=np.float32).ravel()
    q_norm = float(np.linalg.norm(q))
    if not np.isfinite(q_norm) or q_norm <= 0:
        raise err("MEDIA", "Embedding backend returned an invalid query vector")
    ref = str(bundle[4]) if isinstance(bundle, tuple) and len(bundle) > 4 else model_key
    hits: list[dict] = []
    not_indexed: list[dict] = []
    indexed_now: list[str] = []
    attempts = deferred = 0
    for pos, (aid, info) in enumerate(visual):
        if ctx is not None:
            ctx.check()
            ctx.progress("scoring_samples", pos, len(visual))
        try:
            src = _index_source(s, project_id, aid, info)
            signature = _source_signature(src, info)
            result = _cached_vectors(embedding_path(s, project_id, aid), signature, index_key)
            if result is None or result[0].shape[1] != q.size:
                if attempts >= INDEX_PER_CALL_CAP:
                    deferred += 1
                    not_indexed.append({"asset_id": aid, "code": "INDEX_DEFERRED"})
                    continue
                attempts += 1
                result = _index_asset(s, project_id, aid, info, src, signature, index_key,
                                      backend, bundle, opts)
                indexed_now.append(aid)
            vectors, times, duration = result
            if vectors.shape[1] != q.size:
                raise err("MEDIA", "Text and image embedding dimensions differ")
            norms = np.linalg.norm(vectors, axis=1) * q_norm
            scores = np.full(len(vectors), -np.inf, dtype=np.float32)
            np.divide(vectors @ q, norms, out=scores, where=(norms > 0) & np.isfinite(norms))
            best = int(np.argmax(scores))
            if not np.isfinite(scores[best]):
                raise err("MEDIA", "Asset has no usable embedding vectors")
            offset = int(times[best])
            hit: dict[str, Any] = {"asset_id": aid, "kind": info["kind"],
                                   "score": round(float(scores[best]), 4),
                                   "sample_ms": offset, "samples_scored": len(times)}
            if duration > 0:
                hit["inspect_request"] = {"project_id": project_id, "asset_id": aid,
                                          "start_sec": max(0, offset - 1000) / 1000,
                                          "end_sec": min(duration, offset + 1000) / 1000}
            hits.append(hit)
        except DomainError as exc:
            if asset_id:
                raise
            not_indexed.append({"asset_id": aid, "code": exc.payload.get("code", "MEDIA")})
        except (OSError, ValueError, RuntimeError):
            if asset_id:
                raise err("MEDIA", "Could not index media", location={"asset_id": aid}) from None
            not_indexed.append({"asset_id": aid, "code": "MEDIA"})
    hits.sort(key=lambda h: -h["score"])
    return {"query": query, "mode": "semantic", "model": ref,
            "hits": hits[:max(1, min(limit, 50))], "indexed_this_call": indexed_now,
            "not_indexed": not_indexed[:50], "not_indexed_count": len(not_indexed),
            "deferred_count": deferred, "assets_scored": len(hits), "requires_review": True,
            "sample_timing": "source_seek_approximate",
            "note": "Cosine similarity of sampled frames. Review the returned source range before cutting."}

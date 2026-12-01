"""Optional semantic footage search (P3 extra, never a default dependency)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import numpy as np

from vidcraft.settings import Settings

INDEX_PER_CALL_CAP = 2
INDEX_FRAMES = 8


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
    return _reg.get("embedding", backend.name).handler.load(s, opts)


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
        if tag:
            return f"{backend_name}::{arch}::tag:{tag}"
        pt = _resolve_clip_path(model or getattr(opts, "model", "") or None)
        if pt is not None:
            return f"{backend_name}::{arch}::{pt}"
        return f"{backend_name}::{arch}::default"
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
        if _mps is not None and _mps.is_available():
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
        base["device"] = device or preset.device or "auto"
        base["arch"] = preset.arch or "ViT-B-32"
        base["pretrained"] = preset.pretrained or ""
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
    pt = _resolve_clip_path(model_arg) if model_arg else None
    tag = ""
    if pt is None or not pt.exists():
        # pretrained may be a cached HF tag (e.g. laion2b_s34b_b79k) the user
        # fetched through open_clip tooling or a custom preset value.
        tag = pretrained or ""
        if tag:
            pt = None
        else:
            pt = _cached_clip_path()
    if pt is not None and not pt.exists():
        pt = None
    if (pt is None or not pt.exists()) and not tag:
        from vidcraft.domain.errors import err as _err

        raise _err("NEEDS_MODEL", "CLIP needs a local .pt checkpoint; VIDCraft never "
                                  "downloads weights implicitly",
                   location={"model": model_arg}, recoverable=True,
                   suggestions=[{"hint": "explicit opt-in fetch: "
                                         "vidcraft models fetch --clip "
                                         "(or set VID_CRAFT_CLIP=/path/to/open_clip_model.pt)"}])
    # open_clip spells it "transforms" (plural); "transformers" does not exist.
    if tag:
        clip, _, preprocess = open_clip.create_model_and_transforms(
            arch, pretrained=tag, device=dev)
        ref = f"{arch}::{tag}@{dev}"
    else:
        clip, _, preprocess = open_clip.create_model_and_transforms(
            arch, pretrained=str(pt), device=dev)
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
    size = int(getattr(opts, "image_size", 0) or 0)
    if size:
        preprocess = _resized_preprocess(preprocess, size)
    vecs: list = []
    with torch.no_grad():
        for i in range(0, max(1, len(images)), batch):
            for im in images[i:i + batch]:
                if not isinstance(im, PIL.Image.Image):
                    im = PIL.Image.fromarray(np.asarray(im)[..., ::-1]
                                             if np.asarray(im).ndim == 3
                                             else np.asarray(im)).convert("RGB")
                else:
                    im = im.convert("RGB")
                t = preprocess(im).unsqueeze(0).to(device)
                v = clip.encode_image(t).float().cpu().numpy().ravel()
                nrm = float(np.linalg.norm(v))
                vecs.append((v / nrm).astype(np.float32) if (normalize and nrm > 0)
                            else v.astype(np.float32))
    return vecs


def _resized_preprocess(preprocess, size: int):
    """Rebuild the open_clip image pipeline at a different square size.

    Mean/std/normalization stay exactly the model's own; only the resize
    changes, so a custom size never silently changes the embedding space.
    """
    import open_clip

    try:
        from torchvision import transforms as _t

        for step in getattr(preprocess, "transforms", ()):
            if isinstance(step, _t.Normalize):
                mean, std = list(step.mean), list(step.std)  # noqa: C408
                return _t.Compose([
                    _t.Resize((size, size),
                              interpolation=step if False else _t.InterpolationMode.BICUBIC),
                    _t.CenterCrop(size),
                    _t.ToTensor(),
                    _t.Normalize(mean, std),
                ])
    except Exception:  # noqa: BLE001 — unknown pipeline, keep the default
        pass
    try:
        return open_clip.image_transform(
            open_clip.get_model_config(getattr(preprocess, "__class__", object)).get(
                "image_mean", (0.48145466, 0.4578275, 0.40821073)),
            open_clip.get_model_config("ViT-B-32").get(
                "image_std", (0.26862954, 0.26130258, 0.27577711)),
            image_size=size)
    except Exception:  # noqa: BLE001
        return preprocess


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


def embed_asset(s: Settings, project_id: str, asset_id: str,
                model: str | None = None, n: int = INDEX_FRAMES,
                device: str | None = None, arch: str | None = None,
                batch_size: int | None = None,
                normalize: bool | None = None) -> dict:
    """Embed an asset (mean-pooled frames). Cached by content sha256."""
    from PIL import Image

    from vidcraft.app.assets import _resolve_asset, get_assets_manifest
    from vidcraft.media import probe as _probe
    from vidcraft.render import frames as _frames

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
    from vidcraft.ai.registry import registry as _reg

    opts, _preset = _embed_opts(model=model, device=device, arch=arch,
                                frames=n, batch_size=batch_size,
                                normalize=normalize)
    backend = _reg.resolve("embedding", opts.backend)
    digest = info.get("sha256", "")
    model_key = _model_key(s, model, backend.name, opts)
    out = embedding_path(s, project_id, asset_id)
    if out.exists() and digest:
        try:
            with np.load(out, allow_pickle=False) as z:
                # A different model means different space: never reuse vectors
                # from another checkpoint/arch just because the bytes match.
                if (str(z.get("sha256", "")) == digest and "vec" in z
                        and str(z.get("model", "")) == model_key):
                    return {"asset_id": asset_id, "cached": True,
                            "model": str(z.get("model", ""))}
        except Exception:  # noqa: BLE001 — corrupt cache re-embeds
            pass
    kind = info.get("kind", "image")
    if kind == "image":
        with Image.open(src) as im:
            frames_rgb = [im.convert("RGB")]
    else:
        try:
            duration = float(_probe.probe(s, src).get("duration", 0) or 0)
        except Exception:  # noqa: BLE001
            duration = 0.0
        if duration <= 0:
            from vidcraft.domain.errors import err as _err

            raise _err("MEDIA", f"Asset {asset_id} has no decodable duration",
                       location={"asset_id": asset_id})
        n_eff = max(1, min(int(opts.frames_per_video), 64))
        times = [duration * (i + 0.5) / n_eff for i in range(n_eff)]
        grabbed = _frames.grab_frames(src, times)
        if not grabbed:
            from vidcraft.domain.errors import err as _err

            raise _err("MEDIA", f"No decodable frames in {asset_id}",
                       location={"asset_id": asset_id})
        # BGR numpy -> PIL RGB in RAM; no temp PNG round-trip.
        frames_rgb = [Image.fromarray(g[:, :, ::-1]) for g in grabbed]
    from vidcraft.media import model_cache as _mc

    def _evict(obj):
        try:
            import torch as _t

            if _t.cuda.is_available():
                _t.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass

    bundle = _mc.get_or_load(
        ("embed", backend.name, model_key, opts.device),
        lambda: backend.handler.load(s, opts), on_evict=_evict)
    vecs = backend.handler.encode_images(bundle, frames_rgb, opts)
    if not vecs:
        from vidcraft.domain.errors import err as _err

        raise _err("MEDIA", f"Nothing embedded for {asset_id}",
                   location={"asset_id": asset_id})
    import numpy as _np

    mean = _np.mean(_np.stack(vecs), axis=0)
    if opts.normalize:
        mean = mean / max(float(_np.linalg.norm(mean)), 1e-12)
    ref = str(bundle[4]) if isinstance(bundle, tuple) and len(bundle) > 4 else model_key
    out.parent.mkdir(parents=True, exist_ok=True)
    _np.savez_compressed(out, vec=mean.astype(_np.float32),
                         sha256=_np.array(digest), model=_np.array(model_key))
    return {"asset_id": asset_id, "cached": False, "model": ref,
            "frames": len(vecs)}


def search(s: Settings, project_id: str, query: str,
           model: str | None = None, limit: int = 10,
           device: str | None = None, arch: str | None = None) -> dict:
    """Rank indexed assets by text-query cosine. Embeds at most
    INDEX_PER_CALL_CAP unindexed assets; the rest are reported, not blocked on."""
    from vidcraft.app.assets import get_assets_manifest

    if not query or not query.strip():
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", "Semantic search needs a non-empty query",
                   location={"query": query})
    from vidcraft.ai.registry import registry as _reg
    from vidcraft.media import model_cache as _mc

    opts, _preset = _embed_opts(model=model, device=device, arch=arch)
    backend = _reg.resolve("embedding", opts.backend)
    model_key = _model_key(s, model, backend.name, opts)
    bundle = _mc.get_or_load(
        ("embed", backend.name, model_key, opts.device),
        lambda: backend.handler.load(s, opts))
    import numpy as _np

    q = _np.asarray(backend.handler.encode_text(bundle, query, opts),
                    dtype=_np.float64).ravel()
    manifest = get_assets_manifest(s, project_id)
    ref = str(bundle[4]) if isinstance(bundle, tuple) and len(bundle) > 4 else model_key
    hits, indexed_now, not_indexed = [], [], []
    for aid, info in manifest.items():
        if info.get("kind") not in ("image", "video"):
            continue
        out = embedding_path(s, project_id, aid)
        vec = None
        if out.exists():
            try:
                with np.load(out, allow_pickle=False) as z:
                    # model_key (backend+arch+checkpoint), not the display ref:
                    # the device suffix (@cuda/@cpu) must not invalidate cache.
                    if (str(z.get("sha256", "")) == (info.get("sha256", "") or "x")
                            and str(z.get("model", "")) == model_key):
                        vec = np.asarray(z["vec"], dtype=np.float64).ravel()
            except Exception:  # noqa: BLE001
                vec = None
        if vec is None:
            if len(indexed_now) < INDEX_PER_CALL_CAP:
                try:
                    embed_asset(s, project_id, aid, model, device=device,
                                arch=arch)
                    indexed_now.append(aid)
                except Exception as e:  # noqa: BLE001
                    not_indexed.append({"asset_id": aid,
                                        "reason": str(e)[:160]})
                    continue
                with np.load(out, allow_pickle=False) as z:
                    vec = np.asarray(z["vec"], dtype=np.float64).ravel()
            else:
                not_indexed.append({"asset_id": aid,
                                    "reason": "cap reached; run footage_search again"})
                continue
        hits.append({"asset_id": aid, "kind": info.get("kind", ""),
                     "score": round(cosine(q, vec), 4)})
    hits.sort(key=lambda h: -h["score"])
    return {"query": query, "mode": "semantic", "model": ref,
            "hits": hits[:max(1, min(limit, 50))],
            "indexed_this_call": indexed_now, "not_indexed": not_indexed,
            "requires_review": True,
            "note": "embedding similarity only (no understanding); the reviewing "
                    "agent decides meaning after looking at the storyboard"}

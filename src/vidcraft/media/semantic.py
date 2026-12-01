"""Optional semantic footage search (P3 extra, never a default dependency)."""
from __future__ import annotations

import os
from pathlib import Path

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

    dev = _pick_device(device, torch)  # validated before touching the disk
    pt = _resolve_clip_path(model)
    if pt is None or not pt.exists():
        from vidcraft.domain.errors import err as _err

        raise _err("NEEDS_MODEL", "CLIP needs a local .pt checkpoint; VIDCraft never "
                                  "downloads weights implicitly",
                   location={"model": str(model or "")}, recoverable=True,
                   suggestions=[{"hint": "explicit opt-in fetch: "
                                         "vidcraft models fetch --clip "
                                         "(or set VID_CRAFT_CLIP=/path/to/open_clip_model.pt)"}])
    device = dev
    # open_clip spells it "transforms" (plural); "transformers" does not exist.
    clip, _, preprocess = open_clip.create_model_and_transforms(
        "ViT-B-32", pretrained=str(pt), device=device)
    clip.eval()
    tokenizer = open_clip.get_tokenizer("ViT-B-32")
    return clip, preprocess, tokenizer, device, str(pt)


def _model_key(s: Settings, model: str | None) -> str:
    """Cache key for the CLIP checkpoint (resolved path, else 'default')."""
    pt = _resolve_clip_path(model)
    return str(pt) if pt is not None else "default"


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


def embed_asset(s: Settings, project_id: str, asset_id: str,
                model: str | None = None, n: int = INDEX_FRAMES,
                device: str | None = None) -> dict:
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
    digest = info.get("sha256", "")
    model_key = _model_key(s, model)
    out = embedding_path(s, project_id, asset_id)
    if out.exists() and digest:
        try:
            with np.load(out, allow_pickle=False) as z:
                # A different CLIP checkpoint means different space: never
                # reuse vectors from another model just because the bytes match.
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
        n = max(1, min(int(n), 16))
        times = [duration * (i + 0.5) / n for i in range(n)]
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

    clip, preprocess, _tok, device, ref = _mc.get_or_load(
        ("clip", str(_model_key(s, model)), device or "auto"),
        lambda: _load_model(s, model, device), on_evict=_evict)
    import torch

    vecs = []
    with torch.no_grad():
        for im in frames_rgb:
            t = preprocess(im).unsqueeze(0).to(device)
            v = clip.encode_image(t).float().cpu().numpy().ravel()
            nrm = float(np.linalg.norm(v))
            if nrm > 0:
                vecs.append(v / nrm)
    if not vecs:
        from vidcraft.domain.errors import err as _err

        raise _err("MEDIA", f"Nothing embedded for {asset_id}",
                   location={"asset_id": asset_id})
    mean = np.mean(np.stack(vecs), axis=0)
    mean = mean / max(float(np.linalg.norm(mean)), 1e-12)
    out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out, vec=mean.astype(np.float32),
                        sha256=np.array(digest), model=np.array(model_key))
    return {"asset_id": asset_id, "cached": False, "model": ref,
            "frames": len(vecs)}


def search(s: Settings, project_id: str, query: str,
           model: str | None = None, limit: int = 10,
           device: str | None = None) -> dict:
    """Rank indexed assets by text-query cosine. Embeds at most
    INDEX_PER_CALL_CAP unindexed assets; the rest are reported, not blocked on."""
    from vidcraft.app.assets import get_assets_manifest

    if not query or not query.strip():
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", "Semantic search needs a non-empty query",
                   location={"query": query})
    from vidcraft.media import model_cache as _mc

    _clip, _pre, tokenizer, device, ref = _mc.get_or_load(
        ("clip", _model_key(s, model), device or "auto"),
        lambda: _load_model(s, model, device))
    import torch

    with torch.no_grad():
        q = _clip.encode_text(tokenizer([query]).to(device)).float().cpu().numpy().ravel()
    q = q / max(float(np.linalg.norm(q)), 1e-12)
    manifest = get_assets_manifest(s, project_id)
    hits, indexed_now, not_indexed = [], [], []
    for aid, info in manifest.items():
        if info.get("kind") not in ("image", "video"):
            continue
        out = embedding_path(s, project_id, aid)
        vec = None
        if out.exists():
            try:
                with np.load(out, allow_pickle=False) as z:
                    if (str(z.get("sha256", "")) == (info.get("sha256", "") or "x")
                            and str(z.get("model", "")) == ref):
                        vec = np.asarray(z["vec"], dtype=np.float64).ravel()
            except Exception:  # noqa: BLE001
                vec = None
        if vec is None:
            if len(indexed_now) < INDEX_PER_CALL_CAP:
                try:
                    embed_asset(s, project_id, aid, model, device=device)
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

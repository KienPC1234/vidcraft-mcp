"""Local object detection (Ultralytics YOLO, optional extra, no models by default).

Boxes are measurements, never verdicts: the module reports what it saw with
confidence scores, associates repeats into tracks by IoU, and suggests crop
windows. The reviewing agent decides meaning and applies any reframe with
motion_add — nothing is ever auto-cut or auto-cropped here.

Weights are never downloaded implicitly: `vidcraft models fetch --detect`
is the single blessed network path, and run_load only opens a local .pt.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from vidcraft.settings import Settings

DETECT_DIRNAME = "models"
DEFAULT_MODEL = "yolov8n"

# Pinned release asset (verified reachable; receipt records the sha256 of
# what was actually fetched). Ultralytics package + weights are AGPL-3.0,
# compatible with this project's AGPL-3.0-only license.
DETECT_ASSETS: dict[str, dict[str, str]] = {
    "yolov8n": {
        "url": "https://github.com/ultralytics/assets/releases/download/v8.3.0/yolov8n.pt",
        "license": "AGPL-3.0 (Ultralytics weights + code)",
    },
}


def cache_dir() -> Path:
    raw = os.environ.get("VIDCRAFT_MODEL_CACHE", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".cache" / "vidcraft" / DETECT_DIRNAME


def _resolve_model_path(model: str | None) -> Path | None:
    want = (model or os.environ.get("VID_DETECT_MODEL", "")).strip()
    if want:
        return Path(want).expanduser()
    cand = cache_dir() / f"{DEFAULT_MODEL}.pt"
    return cand if cand.exists() else None


def _pick_device(prefer: str | None) -> str:
    """auto|cpu|cuda. cuda without a torch-visible GPU fails loudly; auto
    lets ultralytics choose (GPU when torch sees one)."""
    want = (prefer or "auto").strip().lower()
    if want not in ("auto", "cpu", "cuda"):
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", "device must be auto|cpu|cuda",
                   location={"device": prefer})
    if want == "cuda":
        try:
            import torch

            if not torch.cuda.is_available():
                raise RuntimeError("no CUDA")
        except ImportError as e:
            from vidcraft.domain.errors import err as _err

            raise _err("NEEDS_EXTRA", "device=cuda needs torch (vision extra)",
                       location={"device": prefer}) from e
        except Exception as e:  # noqa: BLE001 — torch present, no GPU
            from vidcraft.domain.errors import err as _err

            raise _err("NO_CUDA", "device=cuda but torch sees no CUDA GPU; "
                                  "use device=auto (falls back to CPU)",
                       location={"device": prefer}, recoverable=True) from e
        return "0"
    if want == "cpu":
        return "cpu"
    return ""  # ultralytics default: best available


def run_load(s: Settings, opts: Any):
    """Load a local YOLO checkpoint. Returns (model, names, device, ref)."""
    try:
        from ultralytics import YOLO  # noqa: F401
    except ImportError as e:
        from vidcraft.domain.errors import err as _err

        raise _err("NEEDS_EXTRA", "Detection needs the ultralytics package "
                                  "(uv pip install ultralytics); nothing else changes",
                   location={}, recoverable=True,
                   suggestions=[{"hint": "uv pip install ultralytics, then "
                                         "vidcraft models fetch --detect"}]) from e
    from ultralytics import YOLO

    model_arg = str(getattr(opts, "model", "") or "")
    pt = _resolve_model_path(model_arg) if model_arg else _resolve_model_path(None)
    if pt is None or not pt.exists():
        from vidcraft.domain.errors import err as _err

        raise _err("NEEDS_MODEL", "Detection needs a local YOLO .pt; VIDCraft never "
                                  "downloads weights implicitly",
                   location={"model": model_arg}, recoverable=True,
                   suggestions=[{"hint": "explicit opt-in fetch: "
                                         "vidcraft models fetch --detect "
                                         "(or set VID_DETECT_MODEL=/path/to/yolo.pt)"}])
    device = _pick_device(getattr(opts, "device", None))
    model = YOLO(str(pt))
    names = getattr(model, "names", {}) or {}
    return model, names, device, f"yolo::{pt.name}@{device or 'auto'}"


def run_detect(bundle: Any, images: list, opts: Any) -> list:
    """Detect on RGB images (PIL or numpy). Returns per-frame box lists."""
    import numpy as np

    model, names, device, _ref = bundle
    want_classes = {c.strip().lower() for c in
                    (getattr(opts, "classes", []) or []) if str(c).strip()}
    conf = float(getattr(opts, "conf", 0.25) or 0.0)
    iou = float(getattr(opts, "iou", 0.45) or 0.0)
    size = int(getattr(opts, "image_size", 640) or 640)
    kwargs: dict[str, Any] = {"conf": conf, "iou": iou, "imgsz": size,
                              "verbose": False}
    if device:
        kwargs["device"] = device
    if want_classes and isinstance(names, dict):
        keep = [i for i, n in names.items()
                if str(n).strip().lower() in want_classes]
        if keep:
            kwargs["classes"] = keep
    import PIL.Image

    frames = []
    for im in images:
        if not isinstance(im, PIL.Image.Image):
            arr = np.asarray(im)
            im = (PIL.Image.fromarray(arr[..., ::-1]).convert("RGB")
                  if arr.ndim == 3 else PIL.Image.fromarray(arr).convert("RGB"))
        else:
            im = im.convert("RGB")
        frames.append(im)
    out: list[list[dict]] = []
    results = model.predict(frames, **kwargs)
    for r in results:
        dets = []
        try:
            boxes = r.boxes
            xyxyn = boxes.xyxyn.cpu().numpy()
            confs = boxes.conf.cpu().numpy()
            clss = boxes.cls.cpu().numpy().astype(int)
        except Exception:  # noqa: BLE001 — no boxes on this frame
            out.append([])
            continue
        for (x1, y1, x2, y2), cf, ci in zip(xyxyn, confs, clss):
            label = str(names.get(int(ci), int(ci))).strip().lower() \
                if isinstance(names, dict) else str(int(ci))
            if want_classes and label not in want_classes:
                continue
            dets.append({"cls": label, "conf": round(float(cf), 4),
                         "box": [round(float(x1), 4), round(float(y1), 4),
                                 round(max(0.0, float(x2 - x1)), 4),
                                 round(max(0.0, float(y2 - y1)), 4)]})
        out.append(sorted(dets, key=lambda d: -d["conf"]))
    return out


def _iou(a: list[float], b: list[float]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    union = aw * ah + bw * bh - ix * iy
    return (ix * iy / union) if union > 0 else 0.0


def associate(frames: list[dict], gap_sec: float = 1.0,
              iou_min: float = 0.3) -> list[dict]:
    """Greedy IoU track association over [{t, dets}]. Pure, unit-tested.

    Same class + IoU >= iou_min continues a track; a gap longer than
    gap_sec starts a new one. Returns tracks [{id, cls, boxes: [{t, box,
    conf}]}]. Identity is heuristic — the agent verifies before reframing.
    """
    tracks: list[dict] = []
    for fr in sorted(frames, key=lambda f: f["t"]):
        taken = set()
        for d in sorted(fr.get("dets", []), key=lambda x: -x.get("conf", 0)):
            best, best_iou = None, 0.0
            for tr in tracks:
                if tr["id"] in taken or tr["cls"] != d["cls"]:
                    continue
                last = tr["boxes"][-1]
                if fr["t"] - last["t"] > gap_sec:
                    continue
                v = _iou(last["box"], d["box"])
                if v >= iou_min and v > best_iou:
                    best, best_iou = tr, v
            if best is None:
                best = {"id": f"trk_{len(tracks)}", "cls": d["cls"],
                        "boxes": []}
                tracks.append(best)
            taken.add(best["id"])
            best["boxes"].append({"t": fr["t"], "box": d["box"],
                                  "conf": d["conf"]})
    return tracks


def reframe_windows(track: dict, aspect: float = 9.0 / 16.0,
                    margin: float = 0.15) -> list[dict]:
    """Crop windows that keep the track's subject framed (normalized units).

    One window per tracked box: width from height*aspect, centered on the
    subject, expanded by margin, clamped to frame. Pure data for motion_add.
    """
    out = []
    for b in track.get("boxes", []):
        _x, y, w, h = b["box"]
        cx = _x + w / 2.0
        ch = min(1.0, h * (1.0 + margin))
        cw = min(1.0, ch * aspect)
        x = min(max(cx - cw / 2.0, 0.0), max(0.0, 1.0 - cw))
        yw = min(1.0, y + h / 2.0 + ch / 2.0)
        y0 = max(0.0, yw - ch)
        out.append({"t": b["t"], "x": round(x, 4), "y": round(y0, 4),
                    "w": round(cw, 4), "h": round(ch, 4),
                    "conf": b.get("conf", 0.0)})
    return out


def detect_asset(s: Settings, project_id: str, asset_id: str, opts: Any,
                 start_sec: float = 0.0, end_sec: float = 0.0) -> dict:
    """Sample frames, detect, associate tracks. Cached nothing: measurements
    are cheap to redo and weights may change; callers cache what they need."""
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
    kind = info.get("kind", "image")
    if kind == "image":
        with Image.open(src) as im:
            frames_rgb = [im.convert("RGB")]
        times = [0.0]
        duration = 0.0
    else:
        try:
            duration = float(_probe.probe(s, src).get("duration", 0) or 0)
        except Exception:  # noqa: BLE001
            duration = 0.0
        if duration <= 0:
            from vidcraft.domain.errors import err as _err

            raise _err("MEDIA", f"Asset {asset_id} has no decodable duration",
                       location={"asset_id": asset_id})
        lo = max(0.0, float(start_sec or 0.0))
        hi = float(end_sec or 0.0)
        hi = duration if hi <= lo else min(hi, duration)
        n = max(1, min(int(getattr(opts, "max_frames", 12) or 12), 128))
        times = [round(lo + (hi - lo) * (i + 0.5) / n, 3) for i in range(n)]
        grabbed = _frames.grab_frames(src, times)
        if not grabbed:
            from vidcraft.domain.errors import err as _err

            raise _err("MEDIA", f"No decodable frames in {asset_id}",
                       location={"asset_id": asset_id})
        frames_rgb = [Image.fromarray(g[:, :, ::-1]) for g in grabbed]
    from vidcraft.ai import registry as _reg
    from vidcraft.media import model_cache as _mc

    backend = _reg.resolve("detect", getattr(opts, "backend", None) or "auto")

    def _evict(obj):
        try:
            import torch as _t

            if _t.cuda.is_available():
                _t.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass

    model_arg = str(getattr(opts, "model", "") or "")
    key = ("detect", backend.name, model_arg or "default",
           str(getattr(opts, "device", "") or "auto"))
    bundle = _mc.get_or_load(key, lambda: backend.handler.load(s, opts),
                             on_evict=_evict)
    per_frame = backend.handler.detect(bundle, frames_rgb, opts)
    stamped = [{"t": t, "dets": dets}
               for t, dets in zip(times, per_frame)]
    tracks = associate(stamped,
                       gap_sec=float(getattr(opts, "min_track_gap_sec", 1.0)
                                     or 0.0))
    ref = str(bundle[3]) if isinstance(bundle, tuple) and len(bundle) > 3 else ""
    return {"asset_id": asset_id, "model": ref, "frames": len(times),
            "duration_sec": round(duration, 3),
            "detections": stamped, "tracks": tracks,
            "requires_review": True,
            "note": "boxes are measurements; identity and reframing are the "
                    "reviewing agent's call"}

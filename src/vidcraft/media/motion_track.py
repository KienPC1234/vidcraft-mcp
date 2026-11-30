"""Classical motion tracking (Batch C, no models).

Two read-only analyses; nothing is applied automatically, the agent reviews
the keyframes and applies them with motion_add / mask_track_add:

- camera: dense Farneback flow -> robust global (median) motion per step.
  stabilize = counter high-frequency shake, follow = ride the smoothed trend.
  Offsets are CANVAS pixels, directly usable as motion_add x/y values.
- box: normalized-template tracking (NCC matchTemplate) of a user-supplied
  box. Fixed template size (matches the static-size tracked-mask backend);
  stops early when the score drops, and says so.

Both report quality signals (texture, scores); requires_review is always true.
"""
from __future__ import annotations

import cv2
import numpy as np

from vidcraft.settings import Settings

MAX_SAMPLES = 48
MIN_SAMPLES = 2


def _parse_fps(raw: str, default: float = 30.0) -> float:
    try:
        if "/" in str(raw):
            a, b = str(raw).split("/", 1)
            return float(a) / max(float(b), 1e-9)
        return float(raw)
    except (TypeError, ValueError, ZeroDivisionError):
        return default


def _corner_count(gray) -> int:
    corners = cv2.goodFeaturesToTrack(gray, maxCorners=200, qualityLevel=0.01,
                                      minDistance=8, blockSize=7)
    return 0 if corners is None else len(corners)


def _moving_avg(xs: list[float], win: int) -> list[float]:
    """Centered moving average with linear edge extrapolation.

    Replicate padding bends linear ramps at the edges (a phantom 0.6*step
    offset for window 5) which a stabilizer would then "counter" — invented
    motion. Valid-window averaging plus extrapolation from the core slope is
    exact on linear trends, so flat input stays flat.
    """
    n = len(xs)
    if n <= 2:
        return list(xs)
    win = min(win if win % 2 == 1 else win + 1, n if n % 2 == 1 else n - 1)
    win = max(win, 3)
    pad = win // 2
    core = [sum(xs[i - pad:i + pad + 1]) / win for i in range(pad, n - pad)]
    if len(core) == 1:
        slope0 = slope1 = 0.0
    else:
        slope0 = core[1] - core[0]
        slope1 = core[-1] - core[-2]
    head = [core[0] + slope0 * (i - pad) for i in range(pad)]
    tail = [core[-1] + slope1 * (i - (n - pad - 1)) for i in range(n - pad, n)]
    return head + core + tail


def track(s: Settings, project_id: str, asset_id: str, mode: str = "camera",
          start_sec: float = 0.0, end_sec: float = 0.0, n: int = 24,
          smooth_win: int = 5, box: list[float] | None = None,
          clip_id: str = "") -> dict:
    """Track an asset range. Pure analysis — returns keyframes + quality."""
    from vidcraft.app.assets import get_assets_manifest
    from vidcraft.media import probe as _probe
    from vidcraft.storage.store import load_project

    if mode not in ("camera", "box"):
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", "footage_track mode must be camera|box",
                   location={"mode": mode})
    n = max(MIN_SAMPLES, min(MAX_SAMPLES, int(n)))
    project = load_project(s, project_id)
    manifest = get_assets_manifest(s, project_id)
    info = manifest.get(asset_id)
    if info is None:
        from vidcraft.domain.errors import err as _err

        raise _err("NOT_FOUND", f"Asset {asset_id} not ingested",
                   location={"asset_id": asset_id})
    from vidcraft.app.assets import _resolve_asset

    path = _resolve_asset(s, project_id, info)
    if not path.exists():
        from vidcraft.domain.errors import err as _err

        raise _err("ASSET_OFFLINE", f"Footage for {asset_id} is offline",
                   location={"asset_id": asset_id})
    try:
        duration = float(_probe.probe(s, path).get("duration", 0) or 0)
    except Exception:  # noqa: BLE001
        duration = 0.0
    if end_sec <= 0 or end_sec > duration:
        end_sec = duration
    if not (0 <= start_sec < end_sec) or duration <= 0:
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", "footage_track needs 0 <= start < end within the asset",
                   location={"asset_id": asset_id,
                             "range": [start_sec, end_sec]})
    pfps = project.timebase.fps_num / max(project.timebase.fps_den, 1)
    W, H = project.canvas.width, project.canvas.height
    want = [start_sec + (end_sec - start_sec) * i / (n - 1) for i in range(n)]
    clip = None
    if clip_id:
        try:
            _t, clip = project.find_clip(clip_id)
        except KeyError:
            from vidcraft.domain.errors import err as _err

            raise _err("NOT_FOUND", f"Clip {clip_id} not found",
                       location={"clip_id": clip_id})
    if mode == "camera":
        return _track_camera_dense(path, want, start_sec, pfps, W, H,
                                   smooth_win, clip, info)
    grabbed, times = _grab_at_times(path, want)
    if len(grabbed) < 2:
        from vidcraft.domain.errors import err as _err

        raise _err("MEDIA", f"Only {len(grabbed)} decodable frames in range",
                   location={"asset_id": asset_id})
    # Measure at native resolution (uniform-capped at 960px): template
    # matching is most accurate unscaled, and norms are resolution-independent.
    nw, nh = grabbed[0].shape[1], grabbed[0].shape[0]
    k = min(1.0, 960.0 / max(nw, nh))
    aW, aH = max(1, int(round(nw * k))), max(1, int(round(nh * k)))
    grays = [cv2.cvtColor(g, cv2.COLOR_BGR2GRAY) for g in grabbed]
    if k < 1.0:
        grays = [cv2.resize(g, (aW, aH)) for g in grays]
    texture = float(np.median([_corner_count(g) for g in grays]))
    return _track_box(times, grays, start_sec, pfps, aW, aH, box, texture, clip, info)


def _grab_at_times(path, times: list[float]) -> tuple[list, list[float]]:
    """Sequential decode, then nearest-frame mapping.

    Per-sample POS_MSEC seeks are unreliable on some codecs (glitch frames,
    EOF misses). Reading forward once is exact: every returned frame really
    exists, and its timestamp is its index over the container fps. Times are
    clamped into [0, last-frame-t]; duplicate mappings collapse.
    """
    cap = cv2.VideoCapture(str(path))
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
        count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if fps <= 0 or count <= 0:
            return [], []
        tmax = (count - 1) / fps
        idxs = sorted({min(count - 1, max(0, int(round(min(max(t, 0.0), tmax) * fps))))
                       for t in times})
        want = set(idxs)
        frames: dict[int, object] = {}
        for i in range(idxs[-1] + 1):
            ok, fr = cap.read()
            if not ok or fr is None:
                break
            if i in want:
                frames[i] = fr
        ordered = sorted(frames)
        return [frames[i] for i in ordered], [i / fps for i in ordered]
    finally:
        cap.release()


def _grab_range(path, start_sec: float, end_sec: float,
                max_frames: int = 480) -> tuple[list, list[float], float, int]:
    """Sequential decode of every frame in [start, end] (stride-capped).

    Returns (frames, times, container_fps, stride). Stride keeps long ranges
    tractable (<= max_frames flow fields); the stride is reported so callers
    stay honest about temporal resolution.
    """
    import math

    cap = cv2.VideoCapture(str(path))
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
        count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if fps <= 0 or count <= 0:
            return [], [], 0.0, 1
        i0 = max(0, int(start_sec * fps))
        i1 = min(count - 1, max(i0, int(round(end_sec * fps))))
        span = i1 - i0 + 1
        stride = max(1, math.ceil(span / max(max_frames, 2)))
        frames, times = [], []
        for i in range(i1 + 1):
            ok, fr = cap.read()
            if not ok or fr is None:
                break
            if i >= i0 and ((i - i0) % stride == 0 or i == i1):
                frames.append(fr)
                times.append(i / fps)
        return frames, times, fps, stride
    finally:
        cap.release()


def _clip_frame(asset_t: float, clip, asset_fps: float, pfps: float) -> int:
    """Asset seconds -> clip-local (post-speed) frame for motion_add."""
    rate = float(getattr(clip, "speed", 1.0) or 1.0)
    src_off = float(getattr(clip, "src_in", 0) or 0) / max(asset_fps, 1e-9)
    return max(0, int(round((asset_t - src_off) / max(rate, 1e-9) * pfps)))


def _track_camera_dense(path, want: list[float], start_sec: float, pfps: float,
                        W: int, H: int, smooth_win: int, clip, info) -> dict:
    """Global-motion track over a dense consecutive decode.

    Flow runs between CONSECUTIVE range frames (small displacements, the
    regime Farneback measures well), accumulates into a cumulative path, and
    resamples at the requested sample times. Flowing directly between sparse
    samples invites large-displacement outliers that corrupt the whole path.
    Long ranges stride the accumulation (reported); texture is corner-counted
    on a capped subset.
    """
    import bisect

    from vidcraft.domain.errors import err as _err

    rframes, rtimes, _cfps, stride = _grab_range(path, want[0], want[-1])
    if len(rframes) < 2:
        raise _err("MEDIA", "Only %d decodable frames in range" % len(rframes),
                   location={})
    nw, nh = rframes[0].shape[1], rframes[0].shape[0]
    k = min(1.0, 960.0 / max(nw, nh))
    aW, aH = max(1, int(round(nw * k))), max(1, int(round(nh * k)))
    fx, fy = W / aW, H / aH
    grays = [cv2.cvtColor(g, cv2.COLOR_BGR2GRAY) for g in rframes]
    if k < 1.0:
        grays = [cv2.resize(g, (aW, aH)) for g in grays]
    # consecutive accumulation in analysis pixels
    cx, cy = [0.0], [0.0]
    for a, b in zip(grays, grays[1:]):
        flow = cv2.calcOpticalFlowFarneback(a, b, None, 0.5, 3, 15, 3, 5, 1.2, 0)
        cx.append(cx[-1] + float(np.median(flow[..., 0])))
        cy.append(cy[-1] + float(np.median(flow[..., 1])))

    def _at(xs: list[float], t: float) -> float:
        t = min(max(t, rtimes[0]), rtimes[-1])
        j = max(0, bisect.bisect_right(rtimes, t) - 1)
        if j >= len(xs) - 1:
            return xs[-1]
        t0, t1 = rtimes[j], rtimes[j + 1]
        u = 0.0 if t1 <= t0 else (t - t0) / (t1 - t0)
        return xs[j] * (1 - u) + xs[j + 1] * u

    px = [_at(cx, t) for t in want]
    py = [_at(cy, t) for t in want]
    sx, sy = _moving_avg(px, smooth_win), _moving_avg(py, smooth_win)
    asset_fps = _parse_fps(info.get("fps", "30/1"))
    probe_n = max(1, min(12, len(grays)))
    probe_idx = [int(i * (len(grays) - 1) / (probe_n - 1)) if probe_n > 1 else 0
                 for i in range(probe_n)]
    texture = float(np.median([_corner_count(grays[i]) for i in probe_idx]))
    out: dict = {"mode": "camera", "canvas": [W, H],
                 "texture_corners": round(texture, 1),
                 "steps": len(grays) - 1, "stride": stride,
                 "quality": "low_texture" if texture < 20 else "ok",
                 "requires_review": True}
    for name, invert in (("stabilize", True), ("follow", False)):
        xk, yk = [], []
        # stabilize offsets counter high-frequency shake: smooth - raw.
        # follow offsets ride the smoothed trend from its start.
        # Analysis ran near-native: scale to canvas pixels here.
        for t, r_x, r_y, s_x, s_y in zip(want, px, py, sx, sy):
            if invert:
                ox, oy = (s_x - r_x) * fx, (s_y - r_y) * fy
            else:
                ox, oy = (s_x - sx[0]) * fx, (s_y - sy[0]) * fy
            fr = (_clip_frame(t, clip, asset_fps, pfps) if clip is not None
                  else int(round((t - start_sec) * pfps)))
            xk.append({"frame": fr, "value": round(ox, 2), "interp": "linear"})
            yk.append({"frame": fr, "value": round(oy, 2), "interp": "linear"})
        out[name] = {"x_keys": xk, "y_keys": yk}
    out["note"] = ("canvas-pixel offsets for motion_add x/y "
                   + ("on clip %s (clip-local frames)" % clip.id if clip is not None
                      else "(asset-relative frames: subtract the clip start mapping first)") +
                   "; DATA only, review before applying")
    return out


def _track_box(times, grays, start_sec, pfps, W, H, box, texture, clip, info) -> dict:
    from vidcraft.domain.errors import err as _err

    if (not isinstance(box, (list, tuple)) or len(box) != 4
            or not all(isinstance(v, (int, float)) for v in box)):
        raise _err("SCHEMA", "box mode needs box=[x,y,w,h] normalized in 0..1",
                   location={"box": box})
    x, y, w, h = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 and 0.0 < w <= 1.0 and 0.0 < h <= 1.0):
        raise _err("SCHEMA", "box needs x,y in 0..1 and w,h in (0, 1]",
                   location={"box": box})
    tw, th = max(4, int(round(w * W))), max(4, int(round(h * H)))
    x0, y0 = int(round(x * W)), int(round(y * H))
    tpl = grays[0][max(0, y0):y0 + th, max(0, x0):x0 + tw]
    if tpl.size == 0:
        raise _err("SCHEMA", "box lies fully outside the frame",
                   location={"box": box})
    th, tw = tpl.shape[:2]
    keys = [{"frame": 0, "x": round(x0 / W, 4), "y": round(y0 / H, 4),
             "w": round(tw / W, 4), "h": round(th / H, 4), "interp": "linear"}]
    # SQDIFF (not NCC): zero-mean normalized cross-correlation is undefined
    # for uniform templates (a flat white logo scores noise), while squared
    # difference handles uniform and textured targets alike. stop < 0.6 sim.
    scores = [1.0]
    stopped_early = False
    cx, cy = x0, y0
    for i, g in enumerate(grays[1:], start=1):
        # search ROI: 2x template around the last position, clamped to frame
        rx0 = max(0, cx - tw)
        ry0 = max(0, cy - th)
        rx1 = min(W, cx + 2 * tw)
        ry1 = min(H, cy + 2 * th)
        roi = g[ry0:ry1, rx0:rx1]
        if roi.shape[0] < th or roi.shape[1] < tw:
            stopped_early = True
            break
        res = cv2.matchTemplate(roi, tpl, cv2.TM_SQDIFF_NORMED)
        mn, _mx, mnloc, _mxloc = cv2.minMaxLoc(res)
        sim = round(float(1.0 - mn), 3)
        scores.append(sim)
        if sim < 0.6:
            stopped_early = True
            break
        cx, cy = rx0 + mnloc[0], ry0 + mnloc[1]
        keys.append({"frame": i, "x": round(cx / W, 4), "y": round(cy / H, 4),
                     "w": round(tw / W, 4), "h": round(th / H, 4), "interp": "linear"})
    # map sample indices -> frames (clip-local when a clip is given)
    asset_fps = _parse_fps(info.get("fps", "30/1"))
    for k, t in zip(keys, times[:len(keys)]):
        base = int(round((t - start_sec) * pfps))
        if clip is not None:
            k["frame"] = _clip_frame(t, clip, asset_fps, pfps)
        else:
            k["frame"] = base
    return {"mode": "box", "canvas": [W, H], "mask_keys": keys, "scores": scores,
            "stopped_early": stopped_early,
            "texture_corners": round(texture, 1),
            "requires_review": True,
            "note": ("keyframe geometry for mask_track_add (fixed template size); "
                     "scores < 0.6 stop the track — inspect the strip before applying")}

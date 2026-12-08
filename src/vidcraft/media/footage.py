"""Visual footage intelligence, orchestrated. Classical CV only — no models.

Three disclosure levels so agents never dump hours of video into context:
  1. analyze: technical shot/quality/motion report, cached per asset+params.
  2. storyboard/inspect: frames the agent actually looks at (file or inline).
  3. select: rule-based candidate cuts with technical rationale, always
     flagged requires_review — the agent (or user) decides meaning.
"""
from __future__ import annotations

import base64
import json
from hashlib import sha256
from pathlib import Path
from typing import Any

import cv2

from vidcraft.media import vision as V
from vidcraft.domain.errors import err
from vidcraft.settings import Settings, is_path_allowed

ANALYSIS_VERSION = 2
_DUP_HAMMING = 6  # dHash distance below which frames count as near-duplicates
_DUP_CHANNEL_DELTA = 25  # 8-bit mean BGR difference allowed per channel


def analysis_path(s: Settings, project_id: str, asset_id: str) -> Path:
    return s.project_dir(project_id) / "meta" / "analysis" / f"{asset_id}.json"


def _resolve(s: Settings, project_id: str, asset_id: str) -> tuple[Path, dict]:
    from vidcraft.app.assets import _resolve_asset, get_assets_manifest

    manifest = get_assets_manifest(s, project_id)
    info = manifest.get(asset_id)
    if info is None:
        from vidcraft.domain.errors import err as _err

        raise _err("NOT_FOUND", f"Asset {asset_id} not ingested in {project_id}",
                   location={"asset_id": asset_id})
    path = _resolve_asset(s, project_id, info).resolve()
    if not is_path_allowed(s, path):
        raise err("POLICY", "Media is outside approved roots", location={"asset_id": asset_id})
    if not path.is_file():
        from vidcraft.domain.errors import err as _err

        raise _err("ASSET_OFFLINE", f"Footage for {asset_id} is offline (relink first)",
                   location={"asset_id": asset_id},
                   suggestions=[{"action": "project_maintain(relink)"}])
    if info.get("kind") not in ("image", "video"):
        raise err("SCHEMA", "Footage analysis needs an image or video", location={"asset_id": asset_id})
    return path, info


def analyze(s: Settings, project_id: str, asset_id: str,
            kinds: list[str] | None = None,
            per_shot_samples: int = 5) -> dict:
    """Coarse technical scan. Cached by (sha256, kinds, sampling).

    kinds subset of: shots, quality, motion, duplicates, frozen, black.
    Returns a summary; the full report lives at meta/analysis/{id}.json.
    """
    report, cached = _analysis_report(s, project_id, asset_id, kinds, per_shot_samples)
    return _summary(report, str(analysis_path(s, project_id, asset_id)), cached=cached)


def _analysis_key(path: Path, digest: str, kinds: list[str], per_shot_samples: int) -> str:
    stat = path.stat()
    return (f"v{ANALYSIS_VERSION}|{digest}|{stat.st_size}|{stat.st_mtime_ns}|"
            f"{','.join(sorted(kinds))}|{per_shot_samples}")


def _analysis_report(s: Settings, project_id: str, asset_id: str,
                     kinds: list[str] | None = None, per_shot_samples: int = 5) -> tuple[dict, bool]:
    from vidcraft.storage.store import sha256_file, write_json

    kinds = kinds or ["shots", "quality", "motion", "duplicates"]
    path, info = _resolve(s, project_id, asset_id)
    digest = info.get("sha256") or sha256_file(path)
    key = _analysis_key(path, digest, kinds, per_shot_samples)
    cached = _read_cache(s, project_id, asset_id, key)
    if cached is not None:
        return cached, True
    if not info.get("rel") and info.get("sha256") and sha256_file(path) != digest:
        raise err("CONFLICT", "Linked media differs from the ingested source",
                  location={"asset_id": asset_id})

    kind = info.get("kind", "video")
    if kind == "image":
        report = _analyze_image(path, asset_id, digest, key)
    else:
        report = _analyze_video(s, path, asset_id, digest, key, kinds,
                                per_shot_samples)
    if _analysis_key(path, digest, kinds, per_shot_samples) != key:
        raise err("CONFLICT", "Media changed during analysis", location={"asset_id": asset_id})
    write_json(analysis_path(s, project_id, asset_id), report)
    return report, False


def _read_cache(s: Settings, project_id: str, asset_id: str, key: str) -> dict | None:
    p = analysis_path(s, project_id, asset_id)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    return data if isinstance(data, dict) and data.get("cache_key") == key else None


def _summary(report: dict, artifact: str, cached: bool) -> dict:
    return {"asset_id": report["asset_id"], "cached": cached,
            "kind": report.get("kind", "video"),
            "duration_sec": report.get("duration_sec", 0),
            "shots": len(report.get("shots", [])),
            "shot_ranges": report.get("shots", [])[:80],
            "issues": report.get("issues", [])[:80],
            "issue_count": len(report.get("issues", [])),
            "representatives": [
                {"t": k["t"], "shot": k.get("shot"),
                 "sharpness": k.get("sharpness"), "exposure": k.get("exposure")}
                for k in report.get("keyframes", [])[:80]],
            "motion_peaks": report.get("motion_peaks", [])[:10],
            "duplicate_groups": len(report.get("duplicates", [])),
            "artifact": artifact}


def _analyze_image(path: Path, asset_id: str, digest: str, key: str) -> dict:
    from vidcraft.render import frames as _frames

    img = cv2.imread(str(path))
    if img is None:
        raise RuntimeError(f"cannot decode image {path}")
    rep = {"t": 0.0, "shot": 0, "sharpness": _frames.sharpness_laplacian(img),
           "exposure": V.exposure(img), "hash": V.dhash(img)}
    return {"version": ANALYSIS_VERSION, "cache_key": key, "asset_id": asset_id,
            "sha256": digest, "kind": "image", "duration_sec": 0.0,
            "shots": [{"start": 0.0, "end": 0.0}], "keyframes": [rep],
            "motion_peaks": [], "duplicates": [], "issues": _quality_issues(rep)}


def _analyze_video(s: Settings, path: Path, asset_id: str, digest: str, key: str,
                   kinds: list[str], per_shot: int) -> dict:
    from vidcraft.media import probe as _probe
    from vidcraft.render import frames as _frames

    try:
        duration = float(_probe.probe(s, path).get("duration", 0) or 0)
    except Exception:  # noqa: BLE001
        duration = 0.0
    shots = V.detect_shots(s, path) if "shots" in kinds else [
        {"start": 0.0, "end": round(duration, 3)}]
    keyframes_by_shot: dict[int, dict] = {}
    issues: list[dict] = []
    motion_samples: list[dict] = []
    motion_by_shot: dict[int, float] = {}
    scheduled: list[tuple[int, float]] = []
    for si, sh in enumerate(shots):
        span = max(0.0, sh["end"] - sh["start"])
        n = 1 if span <= 0 else min(per_shot, max(2, int(span / 2.0) + 1))
        times = V.sample_times(sh["start"], max(sh["start"], sh["end"] - 0.04), n)
        scheduled.extend((si, t) for t in times)
    prev_frame, prev_shot = None, -1
    for index, fr in _frames.iter_samples(path, [t for _, t in scheduled]):
        si, t = scheduled[index]
        candidate = {"t": t, "shot": si, "sharpness": _frames.sharpness_laplacian(fr),
                     "exposure": V.exposure(fr)}
        if "duplicates" in kinds:
            candidate.update(hash=V.dhash(fr), mean_bgr=cv2.mean(fr)[:3])
        keyframes_by_shot[si] = V.representative([keyframes_by_shot.get(si, candidate), candidate])
        if prev_frame is not None and prev_shot == si and "motion" in kinds:
            motion = V.motion_between(prev_frame, fr)
            motion_samples.append({"t": t, "motion_in": motion})
            motion_by_shot[si] = max(motion_by_shot.get(si, 0), motion)
        prev_frame, prev_shot = fr, si
    keyframes = list(keyframes_by_shot.values())
    for si, best in keyframes_by_shot.items():
        best["max_sample_motion"] = motion_by_shot.get(si)
        if "quality" in kinds:
            issues.extend(_quality_issues(best, shot=si))
    motion_peaks = _peaks(motion_samples)
    duplicates = _duplicates(keyframes) if "duplicates" in kinds else []
    frozen = _frozen_black(s, path, kinds)
    issues.extend(frozen)
    return {"version": ANALYSIS_VERSION, "cache_key": key, "asset_id": asset_id,
            "sha256": digest, "kind": "video", "duration_sec": round(duration, 3),
            "shots": shots, "keyframes": keyframes, "motion_peaks": motion_peaks,
            "duplicates": duplicates, "issues": issues}


def _quality_issues(rep: dict, shot: int | None = None) -> list[dict]:
    out = []
    ex = rep.get("exposure", {})
    scope = {} if shot is None else {"shot": shot}
    if rep.get("sharpness", 0) == 0 and ex.get("mean_luma", 1) < 5:
        out.append({"kind": "black", "t": rep.get("t", 0.0), **scope,
                    "note": "near-black frame; may be intentional"})
    elif ex.get("dark"):
        out.append({"kind": "underexposed", "t": rep.get("t", 0.0), **scope,
                    "note": "very dark frame; check intent before cutting"})
    elif ex.get("bright"):
        out.append({"kind": "overexposed", "t": rep.get("t", 0.0), **scope,
                    "note": "clipped highlights; check intent before cutting"})
    return out


def _peaks(keyframes: list[dict], top: int = 10) -> list[dict]:
    scored = [(k.get("motion_in", 0.0) or 0.0, k["t"]) for k in keyframes]
    scored.sort(reverse=True)
    return [{"t": t, "motion": m} for m, t in scored[:top] if m > 0]


def _duplicates(keyframes: list[dict]) -> list[list[int]]:
    groups: list[list[int]] = []
    used = set()
    for i, a in enumerate(keyframes):
        if i in used or "hash" not in a:
            continue
        g = [i]
        for j in range(i + 1, len(keyframes)):
            b = keyframes[j]
            if (j not in used and "hash" in b and V.hamming(a["hash"], b["hash"]) <= _DUP_HAMMING
                    and all(abs(x - y) <= _DUP_CHANNEL_DELTA
                            for x, y in zip(a["mean_bgr"], b["mean_bgr"]))):
                g.append(j)
                used.add(j)
        if len(g) > 1:
            used.add(i)
            groups.append(g)
    return groups


def _frozen_black(s: Settings, path: Path, kinds: list[str]) -> list[dict]:
    from vidcraft.render import scan as _scan

    out: list[dict] = []
    if "frozen" in kinds:
        for r in _scan.scan_freeze(s, path):
            out.append({"kind": "frozen", **r,
                        "note": "static segment; may be intentional hold"})
    if "black" in kinds:
        for r in _scan.scan_black(s, path):
            out.append({"kind": "black_range", **r,
                        "note": "black range; may be fade or gap"})
    return out


# --------------------------------------------------------------------------
# storyboard / inspect: frames the agent actually looks at
# --------------------------------------------------------------------------

def _sheet_result(s: Settings, project_id: str, asset_id: str, kind: str,
                  sheet, frames_meta: list[dict], inline: bool) -> dict[str, Any]:
    from vidcraft.storage.atomic import write_bytes

    encoded, buf = cv2.imencode(".png", sheet, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not encoded:
        raise err("MEDIA", "Could not encode the footage contact sheet")
    data = buf.tobytes()
    filename = f"{kind}_{sha256(data).hexdigest()[:24]}.png"
    root = s.project_dir(project_id).resolve() / "renders" / "analysis"
    if root.resolve() != root:
        raise err("POLICY", "Footage screenshot directory is outside the project")
    out = root / filename
    if not out.is_file() or out.is_symlink():
        write_bytes(out, data, durable=False)
    result = {"asset_id": asset_id, "image": str(out), "frames": frames_meta,
              "image_uri": f"vidcraft://frames/{project_id}/footage/{filename}"}
    if inline and len(data) <= 8 * 1024 * 1024:
        result.update(inline_png_base64=base64.b64encode(data).decode(), inline_mime="image/png")
    return result


def storyboard(s: Settings, project_id: str, asset_id: str,
               max_frames: int = 12, inline: bool = False,
               max_width: int = 1280) -> dict:
    """Adaptive contact sheet: one representative frame per shot, more frames
    for longer shots, each annotated with timestamp and technical flags.

    Returns a file path by default. inline=true embeds a downsized PNG as
    base64 for VLM-capable clients — watch token cost; prefer the file first
    and inline only the ranges you intend to cut.
    """
    from vidcraft.render import frames as _frames

    from vidcraft.media.probe import probe

    path, info = _resolve(s, project_id, asset_id)
    kinds = ["shots", "quality", "motion", "duplicates"]
    key = _analysis_key(path, info.get("sha256", ""), kinds, 5)
    report = _read_cache(s, project_id, asset_id, key)
    if report and report["keyframes"]:
        picks = _distribute(report["keyframes"], max_frames)
        sampling = "shot_representatives"
    else:
        duration = 0 if info["kind"] == "image" else float(probe(s, path).get("duration", 0) or 0)
        picks = [{"t": t} for t in V.sample_times(0, duration, max_frames)]
        sampling = "uniform"
    times = [p["t"] for p in picks]
    grabbed = _frames.grab_samples(path, times, max_edge=max_width // 3)
    if not grabbed:
        from vidcraft.domain.errors import err as _err

        raise _err("MEDIA", f"no decodable frames in {asset_id}",
                   location={"asset_id": asset_id})
    sheet = _frames.contact_sheet([g for _, g in grabbed], cols=3)
    h, w = sheet.shape[:2]
    if w > max_width:
        sheet = cv2.resize(sheet, (max_width, int(h * max_width / w)))
    frames_meta = []
    for index, g in grabbed:
        p = picks[index]
        frames_meta.append({"t": p["t"], "shot": p.get("shot"),
                            "sharpness": _frames.sharpness_laplacian(g),
                            "exposure": V.exposure(g)})
    return {**_sheet_result(s, project_id, asset_id, "storyboard", sheet, frames_meta, inline),
            "sampling": sampling}


def _distribute(keyframes: list[dict], max_frames: int) -> list[dict]:
    if len(keyframes) <= max_frames:
        return keyframes
    step = len(keyframes) / max_frames
    return [keyframes[int(i * step)] for i in range(max_frames)]


def inspect_range(s: Settings, project_id: str, asset_id: str,
                  start: float, end: float, n: int = 12,
                  inline: bool = False) -> dict:
    """Dense frame strip over [start, end] with per-frame metrics, for
    understanding an action inside a shot before proposing a cut."""
    from vidcraft.render import frames as _frames

    if start < 0 or end <= start or n < 1:
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", "inspect needs 0 <= start < end and n >= 1",
                   location={"asset_id": asset_id})
    n = min(n, 24)
    path, _ = _resolve(s, project_id, asset_id)
    times = V.sample_times(start, end, n)
    grabbed = _frames.grab_samples(path, times, max_edge=320)
    if not grabbed:
        from vidcraft.domain.errors import err as _err

        raise _err("MEDIA", f"no decodable frames in range [{start}, {end}]",
                   location={"asset_id": asset_id})
    sheet = _frames.contact_sheet([g for _, g in grabbed], cols=4)
    prev = None
    frames_meta = []
    for index, g in grabbed:
        t = times[index]
        m: dict[str, Any] = {"t": round(t, 3),
                             "sharpness": _frames.sharpness_laplacian(g),
                             "exposure": V.exposure(g)}
        if prev is not None:
            m["motion_in"] = V.motion_between(prev, g)
        prev = g
        frames_meta.append(m)
    return _sheet_result(s, project_id, asset_id, "inspect", sheet, frames_meta, inline)


# --------------------------------------------------------------------------
# select: rule-based candidate cuts (technical rationale, always reviewable)
# --------------------------------------------------------------------------

def select(s: Settings, project_id: str, asset_id: str, min_len: float = 1.5,
           max_clips: int = 8, min_sharpness: float = 0.0) -> dict:
    """Propose candidate sub-clips from technically sound segments.

    Rules, all inspectable: skip frozen/black ranges, skip soft/dupe shots,
    keep minimum length, cap count, prefer sharp stable segments. Every
    candidate carries why_* evidence and requires_review=true — meaning is
    decided by the agent (which looked at the storyboard), never by a score.
    """
    rep, _ = _analysis_report(s, project_id, asset_id)
    bad = [(r.get("start", r.get("t", 0.0)), r.get("end", r.get("t", 0.0)))
           for r in rep.get("issues", []) if r.get("kind") in ("frozen", "black_range")]
    dup_idx = {rep["keyframes"][j]["shot"] for g in rep.get("duplicates", []) for j in g[1:]}
    by_shot = {keyframe["shot"]: keyframe for keyframe in rep["keyframes"]}
    cands = []
    for i, sh in enumerate(rep.get("shots", [])):
        dur = sh["end"] - sh["start"]
        if dur < min_len:
            continue
        rep_kf = by_shot.get(i)
        if rep_kf is None:
            continue
        if i in dup_idx:
            why = "duplicate of an earlier shot; kept only if you need the angle"
            keep = False
        elif rep_kf.get("sharpness", 0.0) < min_sharpness and min_sharpness > 0:
            why = "softer than your sharpness floor"
            keep = False
        elif any(s0 < sh["end"] and e0 > sh["start"] for s0, e0 in bad):
            why = "overlaps a frozen/black range; trim around it"
            keep = False
        else:
            why = "Sampled representative passed the requested filters"
            keep = True
        cands.append({"start": sh["start"], "end": sh["end"],
                      "shot": i, "motion": _motion_label(rep_kf.get("max_sample_motion")),
                      "max_sample_motion": rep_kf.get("max_sample_motion"),
                      "sharpness": rep_kf.get("sharpness"),
                      "exposure": rep_kf.get("exposure", {}).get("mean_luma"),
                      "recommended_role": None,
                      "why": why, "keep": keep,
                      "confidence": None,
                      "agent_description": None})
    kept = [c for c in cands if c["keep"]][:max_clips]
    return {"asset_id": asset_id, "candidates": kept,
            "skipped": len(cands) - len(kept),
            "requires_review": True,
            "note": "confidence/agent_description are filled by the reviewing "
                    "agent after looking at the storyboard, not by this tool"}


def _motion_label(m: float | None) -> str:
    if m is None:
        return "unmeasured"
    return "high_motion" if m > 8.0 else ("moderate_motion" if m > 1.5 else "low_motion")

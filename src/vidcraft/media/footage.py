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
from pathlib import Path
from typing import Any

import cv2

from vidcraft.media import vision as V
from vidcraft.settings import Settings

ANALYSIS_VERSION = 1
_DUP_HAMMING = 6  # dHash distance below which frames count as near-duplicates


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
    path = _resolve_asset(s, project_id, info)
    if not path.exists():
        from vidcraft.domain.errors import err as _err

        raise _err("ASSET_OFFLINE", f"Footage for {asset_id} is offline (relink first)",
                   location={"asset_id": asset_id},
                   suggestions=[{"action": "project_maintain(relink)"}])
    return path, info


def analyze(s: Settings, project_id: str, asset_id: str,
            kinds: list[str] | None = None,
            per_shot_samples: int = 5) -> dict:
    """Coarse technical scan. Cached by (sha256, kinds, sampling).

    kinds subset of: shots, quality, motion, duplicates, frozen, black.
    Returns a summary; the full report lives at meta/analysis/{id}.json.
    """
    from vidcraft.storage.store import sha256_file, write_json

    kinds = kinds or ["shots", "quality", "motion", "duplicates"]
    path, info = _resolve(s, project_id, asset_id)
    digest = info.get("sha256") or sha256_file(path)
    key = f"v{ANALYSIS_VERSION}|{digest}|{','.join(sorted(kinds))}|{per_shot_samples}"
    cached = _read_cache(s, project_id, asset_id, key)
    if cached is not None:
        return _summary(cached, str(analysis_path(s, project_id, asset_id)), cached=True)

    kind = info.get("kind", "video")
    if kind == "image":
        report = _analyze_image(path, asset_id, digest, key)
    else:
        report = _analyze_video(s, path, asset_id, digest, key, kinds,
                                per_shot_samples)
    p = analysis_path(s, project_id, asset_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_json(p, report)
    return _summary(report, str(p), cached=False)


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
            "issues": report.get("issues", []),
            "representatives": [
                {"t": k["t"], "shot": k.get("shot"),
                 "sharpness": k.get("sharpness"), "exposure": k.get("exposure")}
                for k in report.get("keyframes", [])],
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
    keyframes: list[dict] = []
    issues: list[dict] = []
    prev_frame = None
    for si, sh in enumerate(shots):
        span = max(0.0, sh["end"] - sh["start"])
        n = 1 if span <= 0 else min(per_shot, max(2, int(span / 2.0) + 1))
        times = V.sample_times(sh["start"], max(sh["start"], sh["end"] - 0.04), n)
        cands = []
        frames = _frames.grab_frames(path, times)
        for t, fr in zip(times, frames):
            cands.append({"t": t, "shot": si,
                          "sharpness": _frames.sharpness_laplacian(fr),
                          "exposure": V.exposure(fr),
                          "hash": V.dhash(fr), "_frame": fr})
            if prev_frame is not None and "motion" in kinds:
                cands[-1]["motion_in"] = V.motion_between(prev_frame, fr)
            prev_frame = fr
        if not cands:
            continue
        best = V.representative(cands)
        keyframes.append({k: v for k, v in best.items() if not k.startswith("_")})
        issues.extend(_quality_issues(best, shot=si))
        for c in cands:
            c.pop("_frame", None)
    motion_peaks = _peaks(keyframes)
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
            if j not in used and "hash" in b and V.hamming(a["hash"], b["hash"]) <= _DUP_HAMMING:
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

    rep = _load_or_analyze(s, project_id, asset_id)
    path, _ = _resolve(s, project_id, asset_id)
    keyframes = rep.get("keyframes", [])
    picks = _distribute(keyframes or [{"t": 0.0, "shot": 0}], max_frames)
    times = [p["t"] for p in picks]
    grabbed = _frames.grab_frames(path, times)
    if not grabbed:
        from vidcraft.domain.errors import err as _err

        raise _err("MEDIA", f"no decodable frames in {asset_id}",
                   location={"asset_id": asset_id})
    sheet = _frames.contact_sheet(grabbed, cols=3)
    h, w = sheet.shape[:2]
    if w > max_width:
        sheet = cv2.resize(sheet, (max_width, int(h * max_width / w)))
    out = (s.project_dir(project_id) / "renders" / "analysis"
           / f"{asset_id}_storyboard.jpg")
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), sheet, [cv2.IMWRITE_JPEG_QUALITY, 82])
    frames_meta = []
    for p, g in zip(picks, grabbed):
        frames_meta.append({"t": p["t"], "shot": p.get("shot"),
                            "sharpness": _frames.sharpness_laplacian(g),
                            "exposure": V.exposure(g)})
    result: dict[str, Any] = {"asset_id": asset_id, "image": str(out),
                              "frames": frames_meta,
                              "note": "file path suits most clients; inline=true "
                                      "embeds base64 for VLM inspection (costs tokens)"}
    if inline:
        ok, buf = cv2.imencode(".png", sheet)
        if ok:
            result["inline_png_base64"] = base64.b64encode(bytes(buf)).decode()
            result["inline_mime"] = "image/png"
    return result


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

    if end <= start or n < 1:
        from vidcraft.domain.errors import err as _err

        raise _err("SCHEMA", "inspect needs 0 <= start < end and n >= 1",
                   location={"asset_id": asset_id})
    n = min(n, 24)
    path, _ = _resolve(s, project_id, asset_id)
    times = V.sample_times(start, end, n)
    grabbed = _frames.grab_frames(path, times)
    if not grabbed:
        from vidcraft.domain.errors import err as _err

        raise _err("MEDIA", f"no decodable frames in range [{start}, {end}]",
                   location={"asset_id": asset_id})
    sheet = _frames.contact_sheet(grabbed, cols=4)
    out = (s.project_dir(project_id) / "renders" / "analysis"
           / f"{asset_id}_{start:.0f}-{end:.0f}_strip.jpg")
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), sheet, [cv2.IMWRITE_JPEG_QUALITY, 85])
    prev = None
    frames_meta = []
    for t, g in zip(times, grabbed):
        m: dict[str, Any] = {"t": round(t, 3),
                             "sharpness": _frames.sharpness_laplacian(g),
                             "exposure": V.exposure(g)}
        if prev is not None:
            m["motion_in"] = V.motion_between(prev, g)
        prev = g
        frames_meta.append(m)
    result: dict[str, Any] = {"asset_id": asset_id, "image": str(out),
                              "frames": frames_meta}
    if inline:
        ok, buf = cv2.imencode(".png", sheet)
        if ok:
            result["inline_png_base64"] = base64.b64encode(bytes(buf)).decode()
            result["inline_mime"] = "image/png"
    return result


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
    rep = _load_or_analyze(s, project_id, asset_id)
    bad = [(r.get("start", r.get("t", 0.0)), r.get("end", r.get("t", 0.0)))
           for r in rep.get("issues", []) if r.get("kind") in ("frozen", "black_range")]
    dup_idx = {j for g in rep.get("duplicates", []) for j in g[1:]}
    cands = []
    for i, sh in enumerate(rep.get("shots", [])):
        dur = sh["end"] - sh["start"]
        if dur < min_len:
            continue
        rep_kf = next((k for k in rep.get("keyframes", []) if k.get("shot") == i), None)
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
            why = "stable, sharp, unique shot"
            keep = True
        role = ("establishing_shot" if i == 0 and dur >= 3.0 else
                "action_beat" if any(p.get("t", 0) >= sh["start"] and p.get("t", 0) <= sh["end"]
                                    for p in rep.get("motion_peaks", [])[:3]) else
                "detail_or_cutaway")
        cands.append({"start": sh["start"], "end": sh["end"],
                      "shot": i, "motion": _motion_label(sh, rep),
                      "sharpness": rep_kf.get("sharpness"),
                      "exposure": rep_kf.get("exposure", {}).get("mean_luma"),
                      "recommended_role": role,
                      "why": why, "keep": keep,
                      "confidence": None,
                      "agent_description": None})
    kept = [c for c in cands if c["keep"]][:max_clips]
    return {"asset_id": asset_id, "candidates": kept,
            "skipped": len(cands) - len(kept),
            "requires_review": True,
            "note": "confidence/agent_description are filled by the reviewing "
                    "agent after looking at the storyboard, not by this tool"}


def _motion_label(sh: dict, rep: dict) -> str:
    pk = [p for p in rep.get("motion_peaks", [])
          if sh["start"] <= p.get("t", -1) <= sh["end"]]
    if not pk:
        return "static"
    m = max(p["motion"] for p in pk)
    return "fast_action" if m > 8.0 else ("moving" if m > 1.5 else "near_static")


def _load_or_analyze(s: Settings, project_id: str, asset_id: str) -> dict:
    import json as _json

    p = analysis_path(s, project_id, asset_id)
    if p.exists():
        try:
            data = _json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("shots") and data.get("keyframes") is not None:
                return data
        except Exception:  # noqa: BLE001
            pass
    analyze(s, project_id, asset_id)  # full kinds; cached subsets are upgraded
    return _json.loads(p.read_text(encoding="utf-8"))

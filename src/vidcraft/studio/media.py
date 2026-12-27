"""Confined media streaming, waveform peaks, and revision diffs for Studio."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from vidcraft.domain.errors import err
from vidcraft.domain.models import Project
from vidcraft.settings import Settings
from vidcraft.storage.project_id import validate_project_id
from vidcraft.storage.store import load_project

MAX_STREAM_BYTES = 512 * 1024 * 1024
STREAM_CHUNK_BYTES = 256 * 1024
_CONTENT_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".m4a": "audio/mp4",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


@dataclass(frozen=True)
class ByteRange:
    start: int
    end: int  # inclusive

    @property
    def length(self) -> int:
        return self.end - self.start + 1


def parse_range(header: str | None, size: int) -> ByteRange | None:
    """Parse one HTTP byte range (single range only; bounded to file size)."""
    if not header:
        return None
    value = header.strip()
    if not value.lower().startswith("bytes=") or "," in value:
        raise ValueError("only a single bytes= range is supported")
    spec = value[6:].strip()
    if "-" not in spec:
        raise ValueError("range must be bytes=start-end")
    left, right = spec.split("-", 1)
    if size <= 0:
        raise ValueError("empty file")
    if left == "":
        if not right.isdigit():
            raise ValueError("invalid suffix range")
        suffix = int(right)
        if suffix <= 0:
            raise ValueError("suffix length must be positive")
        start = max(0, size - suffix)
        end = size - 1
    else:
        if not left.isdigit():
            raise ValueError("range start must be an integer")
        start = int(left)
        end = size - 1 if right == "" else int(right)
    if start >= size or start < 0 or end < start:
        raise ValueError("range is outside the file")
    end = min(end, size - 1)
    return ByteRange(start=start, end=end)


def _project_root(settings: Settings, project_id: str) -> Path:
    validate_project_id(project_id)
    return settings.project_dir(project_id).resolve()


def _confined(root: Path, path: Path, *, location: dict[str, Any]) -> Path:
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise err("POLICY", "Path could not be resolved", location=location) from exc
    if resolved != root and root not in resolved.parents:
        raise err("POLICY", "Path escapes the project workspace",
                  location=location)
    return resolved


def resolve_artifact(
    settings: Settings,
    project_id: str,
    kind: str,
    *,
    revision: int | None = None,
    asset_id: str = "",
) -> tuple[Path, str]:
    """Resolve one allow-listed Studio media artifact with confinement."""
    root = _project_root(settings, project_id)
    try:
        project = load_project(settings, project_id)
    except FileNotFoundError:
        raise err("NOT_FOUND", f"Project {project_id} not found",
                  location={"project_id": project_id}) from None
    rev = int(project.revision if revision is None else revision)
    if rev < 1:
        raise err("SCHEMA", "revision must be >= 1", location={"revision": rev})
    location = {"project_id": project_id, "revision": rev,
                "kind": kind, "asset_id": asset_id}
    if kind in ("preview", "export", "audio"):
        base = root / ("renders" if kind == "preview" else "exports")
        if kind == "preview":
            extra = sorted(base.glob(f"preview_r{rev}_*.mp4")) if base.is_dir() else []
            candidates = [base / f"preview_r{rev}.mp4", *extra]
        elif kind == "export":
            extra = sorted(base.glob(f"export_r{rev}_*.mp4")) if base.is_dir() else []
            candidates = [base / f"export_r{rev}.mp4", *extra]
        else:
            candidates = [base / f"audio_r{rev}.m4a"]
        chosen: Path | None = None
        for cand in candidates:
            if cand.is_file():
                chosen = _confined(root, cand, location=location)
                break
        if chosen is None:
            raise err(
                "NOT_FOUND",
                f"No {kind} artifact for revision {rev}",
                location=location,
                suggestions=[{"action": "start a render job, then retry"}],
            )
        return chosen, _CONTENT_TYPES.get(chosen.suffix.lower(), "application/octet-stream")
    if kind == "source":
        from vidcraft.app.assets import _resolve_asset, get_assets_manifest

        if not asset_id or len(asset_id) > 128 or any(
                ch in asset_id for ch in ("/", "\\", "..", "\x00")):
            raise err("POLICY", "Invalid asset_id", location=location)
        manifest = get_assets_manifest(settings, project_id)
        info = manifest.get(asset_id)
        if not isinstance(info, dict):
            raise err("NOT_FOUND", f"Asset {asset_id!r} not found", location=location)
        resolved = _resolve_asset(settings, project_id, info).resolve()
        # Strict path confinement: Studio only serves bytes living inside the
        # portable project folder (copy-mode source/assets), never arbitrary
        # host paths from a manipulated link-mode manifest.
        confined = _confined(root, resolved, location=location)
        if not confined.is_file():
            raise err("NOT_FOUND", f"Asset {asset_id!r} file is offline",
                      location=location)
        return confined, _CONTENT_TYPES.get(
            confined.suffix.lower(), "application/octet-stream"
        )
    raise err("SCHEMA", f"Unknown media kind {kind!r}", location=location)


def waveform_peaks(
    settings: Settings,
    path: Path,
    *,
    bins: int = 160,
    max_seconds: float = 60.0,
    sample_rate: int = 4000,
) -> dict[str, Any]:
    """Decode bounded mono PCM with FFmpeg and return normalized peak bins."""
    if not path.is_file():
        raise err("NOT_FOUND", "Media file not found")
    cmd = [
        settings.ffmpeg_bin, "-v", "error", "-i", str(path),
        "-t", f"{max_seconds:.3f}", "-vn", "-ac", "1",
        "-ar", str(sample_rate), "-f", "s16le", "pipe:1",
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, timeout=20, shell=False, check=False,
        )
    except Exception as exc:  # noqa: BLE001
        raise err("MEDIA", "Waveform decode failed or timed out") from exc
    if proc.returncode != 0 or not proc.stdout:
        raise err("MEDIA", "Waveform decode failed",
                  suggestions=[{"hint": "artifact has no decodable audio stream"}])
    samples = np.frombuffer(proc.stdout, dtype="<i2").astype(np.float32) / 32768.0
    n = int(samples.size)
    if n == 0:
        return {"available": False, "peaks": [], "bins": 0, "duration_sec": 0.0}
    bin_count = max(8, min(512, int(bins)))
    chunk = max(1, n // bin_count)
    peaks: list[float] = []
    for i in range(bin_count):
        seg = samples[i * chunk:(i + 1) * chunk if i < bin_count - 1 else n]
        if seg.size == 0:
            peaks.append(0.0)
        else:
            peaks.append(float(np.max(np.abs(seg))))
    scale = max(max(peaks), 1e-9)
    return {
        "available": True,
        "peaks": [round(min(1.0, p / scale), 3) for p in peaks],
        "bins": len(peaks),
        "duration_sec": round(n / float(sample_rate), 3),
        "sample_rate": sample_rate,
        "source": path.name,
    }


def project_summary(project: Project) -> dict[str, Any]:
    fps = project.timebase.fps_num / max(project.timebase.fps_den, 1)
    duration = project.duration_frames()
    clips = [
        {
            "clip_id": clip.id,
            "track_id": track.id,
            "track_type": track.type,
            "asset_id": clip.asset_id,
            "kind": "text" if track.type == "text" else (
                "audio" if track.type == "audio" else "visual"
            ),
            "start_frame": clip.start_frame,
            "duration_frames": clip.duration_frames,
            "start_sec": round(clip.start_frame / fps, 4),
            "duration_sec": round(clip.duration_frames / fps, 4),
            "enabled": clip.enabled,
            "text": clip.text[:240] if clip.text else "",
            "style_id": clip.style_id,
            "font_family": clip.font_family,
            "text_style": dict(clip.text_style or {}),
            "template_instance_id": clip.template_instance_id,
            "template_role": clip.template_role,
            "src_in": clip.src_in,
            "src_out": clip.src_out,
            "words": len(clip.words or []),
        }
        for track in project.tracks
        for clip in sorted(track.clips, key=lambda c: (c.start_frame, c.id))
    ]
    tracks = [
        {
            "id": track.id,
            "type": track.type,
            "muted": track.muted,
            "locked": track.locked,
            "template_instance_id": track.template_instance_id,
            "template_role": track.template_role,
            "clips": [clip.id for clip in sorted(
                track.clips, key=lambda c: (c.start_frame, c.id))],
        }
        for track in project.tracks
    ]
    return {
        "project_id": project.project_id,
        "revision": project.revision,
        "profile": project.profile_id,
        "canvas": project.canvas.model_dump(),
        "timebase": project.timebase.model_dump(),
        "fps": round(fps, 4),
        "duration_frames": duration,
        "duration_sec": round(duration / fps, 4),
        "template": {
            "id": project.template_id,
            "version": project.template_version,
            "instance_id": project.template_instance_id,
            "aspect": project.template_aspect,
            "params": dict(project.template_params or {}),
        },
        "brand_kit": dict(project.brand_kit or {}),
        "tracks": tracks,
        "clips": clips,
        "transitions": [
            {"id": tr.id, "left_clip_id": tr.left_clip_id,
             "right_clip_id": tr.right_clip_id,
             "duration_frames": tr.duration_frames}
            for tr in project.transitions
        ],
        "markers": list(project.markers or [])[:100],
    }


def _clip_signature(clip: Any) -> dict[str, Any]:
    return {
        "asset_id": clip.asset_id,
        "track_id": clip.track_id,
        "start_frame": clip.start_frame,
        "duration_frames": clip.duration_frames,
        "src_in": clip.src_in,
        "src_out": clip.src_out,
        "text": clip.text,
        "style_id": clip.style_id,
        "font_family": clip.font_family,
        "text_style": dict(clip.text_style or {}),
        "enabled": clip.enabled,
        "template_instance_id": clip.template_instance_id,
        "template_role": clip.template_role,
        "gain_db": clip.gain_db,
        "speed": clip.speed,
    }


def diff_projects(before: Project, after: Project) -> dict[str, Any]:
    before_clips = {
        c.id: (t.id, c) for t in before.tracks for c in t.clips
    }
    after_clips = {
        c.id: (t.id, c) for t in after.tracks for c in t.clips
    }
    added = sorted(set(after_clips) - set(before_clips))
    removed = sorted(set(before_clips) - set(after_clips))
    changed: list[dict[str, Any]] = []
    for cid in sorted(set(before_clips) & set(after_clips)):
        a = _clip_signature(before_clips[cid][1])
        b = _clip_signature(after_clips[cid][1])
        if a != b:
            changed.append({
                "clip_id": cid,
                "fields": {key: {"before": a[key], "after": b[key]}
                           for key in a if a[key] != b[key]},
            })
    before_tracks = {t.id: t for t in before.tracks}
    after_tracks = {t.id: t for t in after.tracks}
    return {
        "from_revision": before.revision,
        "to_revision": after.revision,
        "duration_delta_frames": after.duration_frames() - before.duration_frames(),
        "canvas_changed": before.canvas.model_dump() != after.canvas.model_dump(),
        "timebase_changed": before.timebase.model_dump() != after.timebase.model_dump(),
        "template": {
            "before": {"id": before.template_id, "version": before.template_version},
            "after": {"id": after.template_id, "version": after.template_version},
            "changed": (before.template_id != after.template_id
                        or before.template_version != after.template_version),
        },
        "tracks_added": sorted(set(after_tracks) - set(before_tracks)),
        "tracks_removed": sorted(set(before_tracks) - set(after_tracks)),
        "clips_added": [after_clips[cid][1].model_dump(mode="json") for cid in added],
        "clips_removed": [before_clips[cid][1].model_dump(mode="json") for cid in removed],
        "clips_changed": changed,
        "summary": {
            "clips_added": len(added),
            "clips_removed": len(removed),
            "clips_changed": len(changed),
            "tracks_added": len(set(after_tracks) - set(before_tracks)),
            "tracks_removed": len(set(before_tracks) - set(after_tracks)),
        },
    }


__all__ = [
    "ByteRange",
    "MAX_STREAM_BYTES",
    "STREAM_CHUNK_BYTES",
    "diff_projects",
    "parse_range",
    "project_summary",
    "resolve_artifact",
    "waveform_peaks",
]

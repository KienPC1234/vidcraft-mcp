"""Timeline integration for Remotion compositions.

A Remotion clip is replaced by an ordinary pre-rendered asset before the
existing FFmpeg compositor runs. Transparent compositions become QTRLE alpha
movies through the same encoder used by VCM; opaque scenes become H.264
clips. Outputs are content-addressed by package hash, composition, effective
props, mapped frame list, canvas, fps, renderer/worker and Remotion versions.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable

from vidcraft.domain.errors import err
from vidcraft.remotion.service import (
    RENDERER_VERSION,
    WORKER_VERSION,
    _bundle_cache,
    _effective_props,
    _load_config_from_source,
    _materialize_source,
    _work_cache,
)
from vidcraft.remotion.worker import effective_sandbox_mode, run_worker
from vidcraft.render.cache_keys import hash_key
from vidcraft.settings import Settings

_FRAME_PATTERN = "frame_%06d.png"


def _cache_dir(s: Settings, key: str) -> Path:
    return s.shared_cache_dir / "render" / "remotion" / key[:2] / key[2:]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _cached_movie(s: Settings, key: str, filename: str,
                  *, require_bwrap: bool = False) -> Path | None:
    directory = _cache_dir(s, key)
    movie = directory / filename
    meta_path = directory / "meta.json"
    try:
        if movie.is_symlink() or meta_path.is_symlink() or not movie.is_file() or not meta_path.is_file():
            return None
        size = movie.stat().st_size
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if (not isinstance(meta, dict) or meta.get("key") != key
                or meta.get("bytes") != size or size <= 0):
            return None
        expected_sha = str(meta.get("sha256", ""))
        if not expected_sha or _sha256_file(movie) != expected_sha:
            # Same-size corruption/tampering is a miss, never a stale hit.
            return None
        adapter_meta = meta.get("adapter")
        cached_sandbox = (
            adapter_meta.get("sandbox", "") if isinstance(adapter_meta, dict) else ""
        )
        if require_bwrap and str(cached_sandbox) != "bwrap":
            return None
        return movie
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _publish(s: Settings, key: str, filename: str, staged: Path, meta: dict[str, Any]) -> Path:
    directory = _cache_dir(s, key)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / filename
    import uuid

    tmp = directory / f".{filename}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        shutil.copyfile(staged, tmp)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    payload = {
        **meta, "key": key, "bytes": target.stat().st_size,
        "sha256": _sha256_file(target), "file": filename,
    }
    meta_path = directory / "meta.json"
    tmp_meta = directory / f".meta.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    tmp_meta.write_text(json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_meta, meta_path)
    return target


def _hardlink_or_copy(source: Path, target: Path) -> None:
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


def prepare_remotion_clip_asset(
    s: Settings,
    *,
    package: Path,
    package_sha: str,
    manifest: Any,
    props: dict[str, Any],
    local_frames: list[int],
    project_fps: Fraction,
    width: int,
    height: int,
    cancel: Callable[[], bool] | None = None,
    require_os_isolation: bool = False,
) -> dict[str, Any]:
    """Render or reuse a pre-rendered movie for one Remotion timeline clip."""
    if not local_frames:
        raise err("SCHEMA", "Remotion clip has no frames to render")
    alpha = str(getattr(manifest.entrypoints[0].role, "value", manifest.entrypoints[0].role)) == "overlay"
    with tempfile.TemporaryDirectory(prefix="timeline-", dir=_work_cache(s)) as temp_name:
        work = Path(temp_name)
        source = _materialize_source(s, package, package_sha, work)
        config = _load_config_from_source(source)
        if int(config.width) != int(width) or int(config.height) != int(height):
            raise err(
                "UNSUPPORTED",
                "Remotion composition canvas must match the project canvas",
                location={"module_id": manifest.id},
                details={
                    "composition": [config.width, config.height],
                    "project": [int(width), int(height)],
                },
                suggestions=[{"hint": "create the project with the composition's canvas or register a matching composition"}],
            )
        effective = _effective_props(config, props)
        from vidcraft.remotion.probe import require_remotion

        probe = require_remotion()
        worker_sandbox = effective_sandbox_mode(s, require_os_isolation=require_os_isolation)
        key = hash_key("remotion_movie", [
            package_sha, WORKER_VERSION, RENDERER_VERSION,
            str(probe.get("remotion_version", "")), str(probe.get("browser_version", "")),
            str(probe.get("runtime_fingerprint", "")), worker_sandbox,
            config.composition, f"{project_fps.numerator}/{project_fps.denominator}",
            width, height, alpha, min(local_frames), max(local_frames),
            len(local_frames), local_frames, effective,
        ])
        filename = "overlay.mov" if alpha else "clip.mp4"
        cached = _cached_movie(s, key, filename, require_bwrap=worker_sandbox == "required")
        if cached is not None:
            cached_adapter: dict[str, Any] = {}
            try:
                loaded_meta = json.loads(
                    (_cache_dir(s, key) / "meta.json").read_text(encoding="utf-8")
                )
                if isinstance(loaded_meta, dict) and isinstance(loaded_meta.get("adapter"), dict):
                    cached_adapter = loaded_meta["adapter"]
            except (OSError, ValueError, TypeError, AttributeError):
                pass
            return {
                "path": cached, "key": key, "alpha": alpha, "rendered": False,
                "filename": filename, "adapter": cached_adapter,
            }

        start = min(local_frames)
        end = max(local_frames)
        base_request = {
            "source_dir": str(source),
            "work_dir": str(work),
            "bundle_root": str(_bundle_cache(s)),
            "source_hash": package_sha,
            "entry": config.entry,
            "composition": config.composition,
            "props": effective,
            "browser_executable": probe["browser_path"],
            "expected_width": config.width,
            "expected_height": config.height,
            "expected_fps_num": config.fps.num,
            "expected_fps_den": config.fps.den,
            "expected_duration_frames": config.duration_frames,
        }
        meta_base = {
            "backend": "remotion",
            "module_id": manifest.id,
            "module_hash": package_sha,
            "composition": config.composition,
            "props": effective,
            "local_frame_range": [start, end],
            "project_frames": len(local_frames),
            "canvas": [width, height],
            "project_fps": f"{project_fps.numerator}/{project_fps.denominator}",
            "composition_fps": f"{config.fps.num}/{config.fps.den}",
            "alpha": alpha,
            "worker_version": WORKER_VERSION,
            "renderer_version": RENDERER_VERSION,
            "runtime_fingerprint": str(probe.get("runtime_fingerprint", "")),
            "sandbox_mode": worker_sandbox,
        }
        if alpha:
            request = {
                **base_request,
                "action": "frames",
                "start_frame": start,
                "end_frame": end,
                "output_dir": str(work / "frames"),
                "concurrency": 4,
            }
            response = run_worker(request, cancel=cancel, sandbox=worker_sandbox, runtime=probe)
            rendered_dir = work / "frames"
            sequence_dir = work / "sequence"
            sequence_dir.mkdir(parents=True, exist_ok=True)
            for index, local_frame in enumerate(local_frames):
                rendered_index = local_frame - start
                source_frame = rendered_dir / f"frame_{rendered_index:06d}.png"
                if not source_frame.is_file():
                    raise err(
                        "REMOTION_RENDER_FAILED",
                        f"Remotion worker did not render local frame {local_frame}",
                    )
                _hardlink_or_copy(source_frame, sequence_dir / f"frame_{index:06d}.png")
            from vidcraft.render.ffmpeg_backend import encode_alpha_png_sequence

            staged = work / "overlay.mov"
            encode_alpha_png_sequence(
                s, sequence_dir, _FRAME_PATTERN,
                project_fps.numerator, project_fps.denominator,
                staged, timeout=max(300, len(local_frames) * 30),
                is_cancelled=cancel,
            )
            final = _publish(s, key, filename, staged, {
                **meta_base,
                "bundle_reused": bool(response.get("bundle_reused")),
                "adapter": response.get("_adapter", {}),
            })
        else:
            expected = list(range(start, end + 1))
            if local_frames != expected:
                raise err(
                    "UNSUPPORTED",
                    "Opaque Remotion timeline clips need contiguous frames at the project frame rate",
                    location={"module_id": manifest.id},
                    suggestions=[{"hint": "match composition fps to project fps or mark the composition alpha=true for overlay remapping"}],
                )
            request = {
                **base_request,
                "action": "media",
                "start_frame": start,
                "end_frame": end,
                "output": str(work / "clip.mp4"),
                "crf": 18,
                "concurrency": 4,
            }
            response = run_worker(request, cancel=cancel, sandbox=worker_sandbox, runtime=probe)
            staged = work / "clip.mp4"
            if not staged.is_file() or staged.stat().st_size <= 0:
                raise err("REMOTION_RENDER_FAILED", "Remotion media worker produced no clip MP4")
            final = _publish(s, key, filename, staged, {
                **meta_base,
                "bundle_reused": bool(response.get("bundle_reused")),
                "adapter": response.get("_adapter", {}),
            })
        return {
            "path": final, "key": key, "alpha": alpha, "rendered": True,
            "filename": filename, "response": response,
            "adapter": response.get("_adapter", {}),
        }


__all__ = ["prepare_remotion_clip_asset"]

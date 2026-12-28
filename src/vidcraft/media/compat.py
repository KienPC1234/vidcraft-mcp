"""Media compatibility reporting for imports and artifact replacement.

Read-only: uses the existing FFprobe/Pillow/GLB validators and never
transcodes or silently degrades media.  Reports distinguish direct support,
existing-conversion support, review-required conditions and unsupported
input.
"""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Any

from vidcraft.domain.errors import err

_VIDEO_DIRECT_EXTS = frozenset({".mp4", ".m4v", ".mov", ".webm", ".mkv"})
_VIDEO_DIRECT_CODECS = frozenset({
    "h264", "hevc", "vp8", "vp9", "av1", "mpeg4", "mjpeg", "prores", "qtrle",
    "png", "gif", "theora",
})
_AUDIO_DIRECT_CODECS = frozenset({
    "pcm_s16le", "pcm_s24le", "pcm_f32le", "pcm_u8", "mp3", "aac", "flac",
    "vorbis", "opus", "alac", "wmav2",
})
_IMAGE_DIRECT_FORMATS = frozenset({"PNG", "JPEG", "WEBP", "BMP", "TIFF", "GIF"})
_HDR_TRANSFERS = frozenset({"smpte2084", "arib-std-b67"})
_TECH_FIELDS = (
    "kind", "duration", "width", "height", "fps", "fps_num", "fps_den",
    "r_fps", "vfr_suspect", "nb_frames", "nb_frames_int", "has_video",
    "has_audio", "vcodec", "acodec", "audio_codec", "field_order",
    "interlaced", "color_transfer", "color_primaries", "color_space",
    "color_range", "pix_fmt", "has_alpha", "alpha", "chroma_location",
    "sample_aspect_ratio", "rotation", "format_name", "format_long_name",
    "bit_rate", "video_duration", "audio_duration", "audio_channels",
    "audio_channel_layout", "audio_sample_rate", "audio_sample_fmt",
    "video_streams", "audio_streams", "subtitle_streams", "streams",
    "image_format", "image_mode", "lut_size", "mesh_count", "triangle_count",
    "texture_count", "animation_count", "mime", "format", "time_base",
    "extension", "container",
)
TECHNICAL_KEYS = frozenset(_TECH_FIELDS)


def technical_report(s, path: Path, kind: str) -> dict[str, Any]:
    """Probe one file into a normalized technical report (read-only)."""
    p = Path(path).expanduser().resolve()
    ext = p.suffix.lower()
    if kind == "image":
        from PIL import Image

        try:
            with Image.open(p) as im:
                w, h = im.size
                mode = im.mode
                alpha = mode in ("RGBA", "LA", "PA") or (
                    mode == "P" and "transparency" in im.info)
                fmt = str(im.format or "")
                animated = bool(getattr(im, "is_animated", False))
                n_frames = int(getattr(im, "n_frames", 1) or 1)
                if not animated:
                    im.load()
        except Exception as exc:  # noqa: BLE001
            raise err("MEDIA", f"Image decode failed: {str(exc)[:200]}",
                      location={"path": str(p)}) from exc
        return {
            "kind": "image", "extension": ext, "container": fmt,
            "image_format": fmt, "width": w, "height": h, "duration": 0.0,
            "fps_num": 0, "fps_den": 1, "has_video": True, "has_audio": False,
            "pix_fmt": mode, "image_mode": mode, "has_alpha": alpha,
            "alpha": alpha, "animated": animated, "n_frames": n_frames,
        }
    if kind == "video":
        from vidcraft.media.probe import probe

        info = probe(s, p)
        return {"kind": "video", "extension": ext,
                "container": info.get("format_name", ""), **info}
    if kind == "audio":
        from vidcraft.media.probe import probe

        info = probe(s, p)
        return {"kind": "audio", "extension": ext,
                "container": info.get("format_name", ""), **info}
    if kind == "model_3d":
        from vidcraft.media.glb import inspect_glb, read_glb

        glb = inspect_glb(read_glb(p)).model_dump()
        return {"kind": "model_3d", "extension": ext, "container": "GLB",
                "format": "GLB", "mime": "model/gltf-binary", "duration": 0.0,
                **glb}
    if kind == "lut":
        from vidcraft.app.assets import _validate_lut_file

        size = _validate_lut_file(p, p)
        return {"kind": "lut", "extension": ext, "lut_size": size, "duration": 0.0}
    if kind == "font":
        return {"kind": "font", "extension": ext, "duration": 0.0}
    raise err("UNSUPPORTED", f"Unsupported media kind: {kind}",
              location={"path": str(p), "kind": kind})


def report_from_record(info: dict[str, Any]) -> dict[str, Any]:
    """Normalize an existing manifest record into the compatibility shape."""
    kind = str(info.get("kind") or "")
    report: dict[str, Any] = {"kind": kind}
    for key in _TECH_FIELDS:
        if key in info:
            report[key] = info[key]
    if kind in ("video", "audio"):
        report.setdefault("has_video", kind == "video")
        report.setdefault("has_audio", kind == "audio" or bool(info.get("has_audio")))
        report.setdefault("fps_num", int(info.get("fps_num") or 0))
        report.setdefault("fps_den", int(info.get("fps_den") or 1))
        report.setdefault("vfr_suspect", bool(info.get("vfr_suspect")))
        report.setdefault("has_alpha", bool(info.get("has_alpha", info.get("alpha"))))
        report.setdefault("alpha", bool(info.get("alpha", info.get("has_alpha"))))
        report.setdefault("audio_channels", int(info.get("audio_channels") or 0))
        report.setdefault("audio_sample_rate", int(info.get("audio_sample_rate") or 0))
    elif kind == "image":
        report.setdefault("has_video", True)
        report.setdefault("has_audio", False)
        report.setdefault("has_alpha", bool(info.get("has_alpha", info.get("alpha"))))
        report.setdefault("alpha", bool(info.get("alpha", info.get("has_alpha"))))
        report.setdefault("pix_fmt", info.get("pix_fmt") or info.get("image_mode") or "")
        report.setdefault("duration", 0.0)
    elif kind == "model_3d":
        for key in ("mesh_count", "triangle_count", "texture_count", "animation_count"):
            report.setdefault(key, int(info.get(key) or 0))
    return report


def _ratio(value: Any) -> tuple[int, int]:
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        return (0, 1)
    try:
        n, d = int(value[0]), int(value[1])
    except (TypeError, ValueError):
        return (0, 1)
    return (n, d) if n > 0 and d > 0 else (0, 1)


def _frame_count(report: dict[str, Any]) -> int:
    raw = report.get("nb_frames_int")
    try:
        n = int(raw or 0)
    except (TypeError, ValueError):
        n = 0
    if n > 0:
        return n
    try:
        n = int(str(report.get("nb_frames") or "0"))
    except (TypeError, ValueError):
        n = 0
    if n > 0:
        return n
    if report.get("kind") in ("image", "model_3d"):
        return 1
    return 0


def technical_verdict(report: dict[str, Any]) -> dict[str, Any]:
    """Classify one media report without touching the project canvas."""
    kind = str(report.get("kind") or "")
    ext = str(report.get("extension") or "").lower()
    checks: list[dict[str, Any]] = []
    verdict = "supported_direct"
    if kind == "video":
        codec = str(report.get("vcodec") or "").lower()
        if not report.get("has_video") or int(report.get("width") or 0) <= 0:
            return {"verdict": "unsupported", "checks": [
                {"code": "NO_VIDEO_STREAM", "severity": "error",
                 "message": "No usable video stream"}]}
        if ext not in _VIDEO_DIRECT_EXTS or codec not in _VIDEO_DIRECT_CODECS:
            verdict = "supported_with_conversion"
            checks.append({"code": "VIDEO_CONVERSION_PATH", "severity": "info",
                           "message": "Container/codec is handled through the existing FFmpeg conversion path",
                           "container": report.get("container", ""), "codec": codec})
        if report.get("has_alpha"):
            checks.append({"code": "ALPHA_STREAM", "severity": "info",
                           "message": "Alpha channel present",
                           "pixel_format": report.get("pix_fmt", "")})
            if ext in (".mp4", ".m4v") and codec in ("h264", "hevc"):
                verdict = "requires_review"
                checks.append({"code": "ALPHA_CONTAINER_REVIEW", "severity": "warn",
                               "message": "H.264/HEVC MP4 usually discards alpha; use a supported alpha container"})
        if report.get("vfr_suspect"):
            verdict = _max_verdict(verdict, "requires_review")
            checks.append({"code": "VARIABLE_FRAME_RATE", "severity": "warn",
                           "message": "Average and real frame rates differ (VFR signal)"})
        if report.get("interlaced"):
            verdict = _max_verdict(verdict, "requires_review")
            checks.append({"code": "INTERLACED", "severity": "warn",
                           "message": "Interlaced video may need review before delivery"})
        if str(report.get("color_transfer") or "").lower() in _HDR_TRANSFERS:
            verdict = _max_verdict(verdict, "requires_review")
            checks.append({"code": "HDR_TRANSFER", "severity": "warn",
                           "message": "HDR transfer curve detected; delivery tone-mapping must be reviewed"})
        if int(report.get("rotation") or 0):
            checks.append({"code": "ROTATION_METADATA", "severity": "warn",
                           "message": "Display rotation metadata present",
                           "rotation": int(report.get("rotation") or 0)})
    elif kind == "audio":
        codec = str(report.get("acodec") or report.get("audio_codec") or "").lower()
        if not report.get("has_audio"):
            return {"verdict": "unsupported", "checks": [
                {"code": "NO_AUDIO_STREAM", "severity": "error",
                 "message": "No usable audio stream"}]}
        if codec not in _AUDIO_DIRECT_CODECS:
            verdict = "supported_with_conversion"
            checks.append({"code": "AUDIO_CONVERSION_PATH", "severity": "info",
                           "message": "Audio codec is handled through the existing FFmpeg conversion path",
                           "codec": codec})
    elif kind == "image":
        fmt = str(report.get("image_format") or report.get("container") or "").upper()
        if fmt and fmt not in _IMAGE_DIRECT_FORMATS:
            verdict = "supported_with_conversion"
            checks.append({"code": "IMAGE_CONVERSION_PATH", "severity": "info",
                           "message": "Image format needs existing conversion", "format": fmt})
        if report.get("animated"):
            verdict = _max_verdict(verdict, "requires_review")
            checks.append({"code": "ANIMATED_IMAGE", "severity": "warn",
                           "message": "Animated still image: only one frame is used as a media asset"})
    elif kind == "model_3d":
        if ext != ".glb" or str(report.get("mime") or "model/gltf-binary") != "model/gltf-binary":
            return {"verdict": "unsupported", "checks": [
                {"code": "MODEL_NOT_GLB", "severity": "error",
                 "message": "Only self-contained binary .glb models are supported"}]}
        checks.append({"code": "GLB_DIRECT", "severity": "info",
                       "message": "Self-contained GLB inspected"})
    elif kind in ("lut", "font"):
        pass
    else:
        return {"verdict": "unsupported", "checks": [
            {"code": "UNKNOWN_KIND", "severity": "error", "message": f"Unknown media kind: {kind!r}"}]}
    return {"verdict": verdict, "checks": checks}


def _max_verdict(a: str, b: str) -> str:
    order = {"supported_direct": 0, "supported_with_conversion": 1,
             "requires_review": 2, "unsupported": 3}
    return a if order.get(a, 3) >= order.get(b, 3) else b


def project_compatibility(project: Any, report: dict[str, Any]) -> dict[str, Any]:
    """Combine technical verdict with project canvas/timebase checks."""
    tech = technical_verdict(report)
    verdict = str(tech["verdict"])
    checks = list(tech["checks"])
    kind = str(report.get("kind") or "")
    if kind in ("video", "image"):
        width = int(report.get("width") or 0)
        height = int(report.get("height") or 0)
        canvas = project.canvas
        if width > 0 and height > 0:
            if (width, height) != (canvas.width, canvas.height):
                checks.append({
                    "code": "RESOLUTION_DIFFERS", "severity": "info",
                    "message": "Media dimensions differ from the project canvas; existing fit/scale rules apply",
                    "media": [width, height], "project": [canvas.width, canvas.height],
                })
            if Fraction(width, height) != Fraction(canvas.width, canvas.height):
                checks.append({
                    "code": "ASPECT_RATIO_DIFFERS", "severity": "warn",
                    "message": "Media aspect ratio differs from the project canvas (framing may change)",
                    "media": f"{width}:{height}", "project": f"{canvas.width}:{canvas.height}",
                })
                verdict = _max_verdict(verdict, "requires_review")
    if kind in ("video", "audio"):
        fps_num = int(report.get("fps_num") or 0)
        fps_den = int(report.get("fps_den") or 1)
        if fps_num > 0:
            media_rate = Fraction(fps_num, fps_den)
            project_rate = Fraction(project.timebase.fps_num, project.timebase.fps_den)
            if media_rate != project_rate:
                checks.append({
                    "code": "FPS_DIFFERS_FROM_PROJECT", "severity": "info",
                    "message": "Media frame rate differs from the project timebase; existing render timing rules apply",
                    "media": f"{media_rate.numerator}/{media_rate.denominator}",
                    "project": f"{project_rate.numerator}/{project_rate.denominator}",
                })
        if kind == "video" and not report.get("has_audio"):
            checks.append({"code": "NO_AUDIO_STREAM", "severity": "info",
                           "message": "Video has no audio stream"})
        if report.get("has_audio"):
            checks.append({
                "code": "AUDIO_LAYOUT", "severity": "info",
                "message": "Audio stream present",
                "codec": report.get("acodec") or report.get("audio_codec") or "",
                "sample_rate": int(report.get("audio_sample_rate") or 0),
                "channels": int(report.get("audio_channels") or 0),
            })
    return {
        "verdict": verdict,
        "supported": verdict != "unsupported",
        "requires_review": verdict == "requires_review",
        "checks": checks,
        "warnings": [c for c in checks if c.get("severity") in ("warn", "error")],
    }


def compare_technical(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Diff two normalized reports and return changed fields + summary flags."""
    diffs: list[dict[str, Any]] = []
    old_aspect = None
    new_aspect = None
    if int(old.get("width") or 0) > 0 and int(old.get("height") or 0) > 0:
        old_aspect = Fraction(int(old["width"]), int(old["height"]))
    if int(new.get("width") or 0) > 0 and int(new.get("height") or 0) > 0:
        new_aspect = Fraction(int(new["width"]), int(new["height"]))
    compare_keys = (
        "kind", "width", "height", "duration", "has_video", "has_audio",
        "vcodec", "acodec", "pix_fmt", "has_alpha", "vfr_suspect",
        "color_transfer", "color_primaries", "color_space", "color_range",
        "audio_sample_rate", "audio_channels", "image_mode",
        "mesh_count", "triangle_count", "texture_count", "animation_count",
        "lut_size",
    )
    for key in compare_keys:
        if key not in old and key not in new:
            continue
        a, b = old.get(key), new.get(key)
        if isinstance(a, float) or isinstance(b, float):
            try:
                changed = abs(float(a or 0) - float(b or 0)) > 1e-6
            except (TypeError, ValueError):
                changed = a != b
        else:
            changed = a != b
        if changed:
            diffs.append({"field": key, "old": a, "new": b})
    old_fps = (int(old.get("fps_num") or 0), int(old.get("fps_den") or 1))
    new_fps = (int(new.get("fps_num") or 0), int(new.get("fps_den") or 1))
    fps_changed = bool(old_fps[0] and new_fps[0] and
                       Fraction(*old_fps) != Fraction(*new_fps))
    if fps_changed:
        diffs.append({"field": "fps",
                     "old": f"{old_fps[0]}/{old_fps[1]}",
                     "new": f"{new_fps[0]}/{new_fps[1]}"})
    old_frames, new_frames = _frame_count(old), _frame_count(new)
    if old_frames != new_frames and (old_frames or new_frames):
        diffs.append({"field": "frame_count", "old": old_frames, "new": new_frames})
    old_duration = float(old.get("duration") or 0)
    new_duration = float(new.get("duration") or 0)
    if abs(old_duration - new_duration) > 1e-6:
        diffs.append({"field": "duration_sec", "old": old_duration, "new": new_duration})
    return {
        "differences": diffs,
        "changed": bool(diffs),
        "resolution_changed": (int(old.get("width") or 0), int(old.get("height") or 0)) !=
                              (int(new.get("width") or 0), int(new.get("height") or 0)),
        "aspect_changed": (old_aspect != new_aspect) if (old_aspect and new_aspect) else False,
        "fps_changed": fps_changed,
        "duration_delta_sec": new_duration - old_duration,
        "duration_delta_frames": new_frames - old_frames if (old_frames or new_frames) else 0,
        "frame_count_old": old_frames,
        "frame_count_new": new_frames,
        "alpha_changed": bool(old.get("has_alpha")) != bool(new.get("has_alpha")),
        "audio_changed": bool(old.get("has_audio")) != bool(new.get("has_audio")),
        "codec_changed": old.get("vcodec") != new.get("vcodec") or old.get("acodec") != new.get("acodec"),
        "color_changed": any(old.get(k) != new.get(k) for k in
                             ("color_transfer", "color_primaries", "color_space", "color_range")),
        "model_changed": any(old.get(k) != new.get(k) for k in
                             ("mesh_count", "triangle_count", "texture_count", "animation_count")),
    }


def frame_count(report: dict[str, Any]) -> int:
    """Public helper: conservative available video frame count (0 = unknown)."""
    return _frame_count(report)

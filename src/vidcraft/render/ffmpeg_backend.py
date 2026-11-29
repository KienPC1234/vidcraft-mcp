"""FFmpeg backend: owns ALL filter construction. MCP/agents never build filters.

Built on ffmpeg-python (typed graph nodes, automatic escaping, list-args
execution) and OpenCV-headless (frame sampling). ffprobe stays a pinned
subprocess because ffmpeg-python cannot set timeouts or custom binaries.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import ffmpeg

from vidcraft.domain.models import Project
from vidcraft.settings import Settings

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def _is_image(p: Path) -> bool:
    return p.suffix.lower() in _IMAGE_EXTS


def _run(cmd: list[str], timeout: int = 600, cwd: Path | None = None) -> None:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           shell=False, cwd=str(cwd) if cwd else None)
    except FileNotFoundError as e:
        raise RuntimeError("ffmpeg not found. Install FFmpeg 7 (see README).") from e
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {(r.stderr or '')[-2000:]}")


def _run_graph(stream: Any, s: Settings, timeout: int = 600, cwd: Path | None = None) -> None:
    """Compile an ffmpeg-python graph and run it with OUR pinned binary.

    compile() output always starts with the exe name; swapping argv[0] keeps
    PATH hijacking and shell injection out while keeping typed construction.
    cwd pins relative filter inputs (e.g. the ASS file) deterministically.
    """
    cmd = list(stream.compile())
    cmd[0] = s.ffmpeg_bin
    cmd[1:1] = ["-hide_banner", "-y", "-v", "error"]
    _run(cmd, timeout=timeout, cwd=cwd)


def _seg_hash(asset_key: str, src_in: int, dur: int, W: int, H: int,
              fps_n: int, fps_d: int, extra: str = "") -> str:
    import hashlib

    h = hashlib.sha1()
    h.update(f"{asset_key}|{src_in}|{dur}|{W}x{H}|{fps_n}/{fps_d}|{extra}".encode())
    return h.hexdigest()[:16]


def _picture(v: Any, W: int, H: int, plan_fps: str, effects: list[dict]) -> Any:
    """Per-segment picture chain. Only registry-tested effect ids land here.

    transform.fill (cover + crop) is the default. transform.fit letterboxes.
    Unknown ids are rejected loudly at patch time, never silently ignored.
    """
    fit = any(e.get("id") == "transform.fit" for e in effects)
    if fit:
        v = v.filter("scale", W, H, force_original_aspect_ratio="decrease")
        v = v.filter("pad", W, H, "(ow-iw)/2", "(oh-ih)/2", color="black")
    else:
        v = v.filter("scale", W, H, force_original_aspect_ratio="increase")
        v = v.filter("crop", W, H)
    for e in effects:
        eid = e.get("id", "")
        p = e.get("params", {})
        if eid == "look.brightness_contrast":
            v = v.filter("eq", brightness=float(p.get("brightness", 0.0)),
                         contrast=float(p.get("contrast", 1.0)))
        elif eid == "look.saturation":
            v = v.filter("eq", saturation=float(p.get("saturation", 1.0)))
    return v.filter("setsar", 1).filter("fps", fps=plan_fps).filter("format", "yuv420p")


def render_project(s: Settings, project: Project, assets: dict[str, Path], out: Path,
                   crf: int = 18, preset: str = "medium") -> Path:
    """M1 renderer. Renders EXACTLY what compiler.compile_project emits.

    Two stages: (1) per-segment cached mp4s, (2) ONE assembly graph
    (concat demuxer + ASS burn + PiP overlay + audio bed + loudness-safe mix)
    so the picture is encoded once, not once per layer.
    Transitions render as cuts (qa.preflight warns); xfade is M4.
    """
    from vidcraft.render import compiler
    from vidcraft.render.subtitle_ass import write_ass

    plan = compiler.compile_project(project)
    fps = plan.fps_num / max(plan.fps_den, 1)
    W, H = plan.width, plan.height
    plan_fps = f"{plan.fps_num}/{plan.fps_den}"
    segments = compiler.video_segments(plan)
    if not segments or all(n.kind == "gap" for n in segments):
        raise RuntimeError("No video clips to render")

    cache = out.parent / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    tmp = out.parent / "_segments"
    tmp.mkdir(parents=True, exist_ok=True)

    seg_files: list[Path] = []
    for n in segments:
        if n.kind == "gap":
            gap_dur = n.duration_frames / fps
            gap = cache / f"gap_{n.duration_frames}_{W}x{H}.mp4"
            if not gap.exists():
                color = ffmpeg.input(
                    f"color=c=black:s={W}x{H}:r={plan_fps}:d={gap_dur:.3f}", f="lavfi")
                _run_graph(ffmpeg.output(color, str(gap),
                                         vcodec="libx264", pix_fmt="yuv420p"), s)
            seg_files.append(gap)
            continue
        src = assets.get(n.params["asset_id"])
        if src is None or not Path(src).exists():
            raise RuntimeError(f"Missing asset {n.params['asset_id']}")
        dur = n.duration_frames / fps
        st = Path(src).stat()
        key = _seg_hash(f"{src}|{st.st_mtime_ns}|{st.st_size}",
                        n.params["src_in"], n.duration_frames, W, H,
                        plan.fps_num, plan.fps_den, repr(sorted(n.params["effects"])))
        seg = cache / f"seg_{key}.mp4"
        if not seg.exists():
            if _is_image(src):
                inp = ffmpeg.input(str(src), loop=1).video
            else:
                opts: dict[str, Any] = {}
                if n.params["src_in"] > 0:
                    opts["ss"] = f"{n.params['src_in'] / fps:.3f}"
                inp = ffmpeg.input(str(src), **opts).video
            v = _picture(inp, W, H, plan_fps, n.params["effects"])
            _run_graph(ffmpeg.output(v, str(seg), t=f"{dur:.3f}",
                                     vcodec="libx264", pix_fmt="yuv420p"), s)
        seg_files.append(seg)

    list_file = tmp / "concat.txt"
    list_file.write_text("\n".join(f"file '{p.resolve().as_posix()}'" for p in seg_files),
                         encoding="utf-8")
    v = ffmpeg.input(str(list_file), f="concat", safe=0).video

    # T1 text burn via libass (Unicode Vietnamese). No-op when no text clips.
    # Bare filename with cwd=tmp: absolute Windows paths break the ass
    # filter's filename:original_size split (drive-letter colon), even escaped.
    ass_path = tmp / "subs.ass"
    if write_ass(project, ass_path) is not None:
        v = v.filter("ass", "subs.ass")

    # V2 overlay: image PiP bottom-right (M1). Video overlays deferred to M4.
    for ov in compiler.overlay_nodes(plan):
        osrc = assets.get(ov.params["asset_id"])
        if osrc is None or not Path(osrc).exists() or not _is_image(osrc):
            continue
        start = ov.start_frame / fps
        end = (ov.start_frame + ov.duration_frames) / fps
        pip = ffmpeg.input(str(osrc)).video.filter("scale", 480, -1)
        v = ffmpeg.overlay(v, pip, x="W-w-40", y="H-h-40",
                           enable=f"between(t,{start:.3f},{end:.3f})")
        break  # M1: first overlay only; multi-overlay compositing is M4

    total = project.duration_frames() / fps
    v = v.filter("tpad", stop=-1, stop_mode="clone", stop_duration=f"{total:.3f}")

    atrack_clips = [n for n in plan.audio_nodes]
    if atrack_clips:
        a = atrack_clips[0]
        asrc = assets.get(a.params["asset_id"])
        if asrc is not None and Path(asrc).exists():
            au = (ffmpeg.input(str(asrc)).audio
                  .filter("atrim", end=f"{total:.3f}")
                  .filter("asetpts", "PTS-STARTPTS")
                  .filter("volume", db_to_gain(a.params.get("gain_db", 0.0))))
            _run_graph(ffmpeg.output(v, au, str(out), t=f"{total:.3f}",
                                     vcodec="libx264", crf=crf, preset=preset,
                                     acodec="aac", **{"b:a": "192k", "ar": "48000"},
                                     movflags="+faststart"), s, cwd=tmp)
            return out
    _run_graph(ffmpeg.output(v, str(out), t=f"{total:.3f}",
                             vcodec="libx264", crf=crf, preset=preset,
                             movflags="+faststart"), s, cwd=tmp)
    return out


def db_to_gain(db: float) -> float:
    return 10.0 ** (db / 20.0)


def storyboard(s: Settings, video: Path, out: Path, n: int = 6) -> Path:
    """Contact sheet via OpenCV sampling (no per-thumb ffmpeg processes)."""
    import cv2

    from vidcraft.render import frames as _frames

    dur = _frames.duration_sec(video)
    n = min(max(n, 1), 12)
    times = [(dur * (i + 0.5) / n) if dur > 0 else 0.0 for i in range(n)]
    grabbed = _frames.grab_frames(video, times)
    if not grabbed:
        raise RuntimeError(f"could not sample frames from {video}")
    out.parent.mkdir(parents=True, exist_ok=True)
    for i, frame in enumerate(grabbed):
        cv2.imwrite(str(out.parent / f"sb_{i:02d}.jpg"),
                    frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
    cv2.imwrite(str(out), _frames.contact_sheet(grabbed))
    return out

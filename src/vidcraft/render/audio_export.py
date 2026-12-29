"""Audio-only delivery: the same mixed bed a video export carries.

Reuses ``compiler.compile_project`` and the backend's private
``_mix_audio_bed`` / ``_run_graph`` (imported, never re-implemented), so an
audio-only file is bit-for-bit the bed of the matching video export: clip
windowing, EQ, fades, ducking, loudness and the limiter all apply.

Output is AAC in ``.m4a`` (``.wav`` stays PCM s16le). An export with no
usable audio raises ``MEDIA`` instead of writing a silent placeholder.
"""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import ffmpeg

from vidcraft.domain.errors import err
from vidcraft.domain.models import Project
from vidcraft.render import compiler, ffmpeg_backend
from vidcraft.settings import Settings

_AUDIO_KBPS_MIN = 8
_AUDIO_KBPS_MAX = 512


def validate_options(bitrate: str = "192k", channels: int = 0) -> None:
    """Fail before a job is queued, not inside the worker."""
    if channels not in (0, 1, 2):
        raise err("SCHEMA", "channels must be 0 (keep), 1 (mono) or 2 (stereo)",
                  location={"channels": channels},
                  suggestions=[{"channels": 0}, {"channels": 1}, {"channels": 2}])
    ffmpeg_backend._parse_kbps(bitrate or "192k", "bitrate",
                               lo=_AUDIO_KBPS_MIN, hi=_AUDIO_KBPS_MAX)


def usable_audio_nodes(project: Project, assets: dict[str, Path],
                       sequences: dict[str, Project] | None = None,
                       asset_meta: dict | None = None) -> list:
    """Compiled audio nodes whose source file is present.

    Overlay video bed nodes need manifest proof of an audio stream (the same
    rule ``render_project`` applies); without a manifest here they stay
    picture-only instead of failing on an image input.
    """
    plan = compiler.compile_project(project, sequences, asset_meta=asset_meta)
    usable = []
    for node in plan.audio_nodes:
        if node.params.get("overlay_audio", False):
            continue
        src = assets.get(node.params.get("asset_id", ""))
        if src is None or not Path(src).exists():
            continue
        usable.append(node)
    return usable


def _duration_frames(project: Project) -> int:
    return int(project.duration_frames())


def _duration_seconds(frames: int, project: Project) -> Fraction:
    return Fraction(frames * max(project.timebase.fps_den, 1),
                    max(project.timebase.fps_num, 1))


def _audio_opts(out: Path, bitrate: str, channels: int) -> dict:
    opts: dict = {"ar": "48000"}
    if channels:
        opts["ac"] = channels
    if out.suffix.lower() == ".wav":
        opts["acodec"] = "pcm_s16le"
    else:
        kbps = ffmpeg_backend._parse_kbps(bitrate or "192k", "bitrate",
                                          lo=_AUDIO_KBPS_MIN,
                                          hi=_AUDIO_KBPS_MAX)
        opts["acodec"] = "aac"
        opts["b:a"] = f"{kbps}k"
    return opts


def render_audio_only(s: Settings, project: Project, assets: dict[str, Path],
                      out: Path, *, bitrate: str = "192k", channels: int = 0,
                      loudness: dict | None = None, duck: dict | None = None,
                      on_proc=None, is_cancelled=None,
                      sequences: dict[str, Project] | None = None,
                      asset_meta: dict | None = None) -> Path:
    """Render the project's audio bed to ``out`` (``.m4a``/``.wav``).

    Duration is exactly ``project.duration_frames()`` in the project
    timebase; silence pads the tail when the bed is shorter. Raises
    ``MEDIA`` when the timeline has no usable audio. ``asset_meta`` is the
    shared asset manifest (``fps_num``/``fps_den``, ``vfr_suspect``); it is
    forwarded to the backend bed so the VFR remap guard covers audio-only
    export too. Omitted (``None``) keeps the legacy behavior exactly — the
    guard sees no manifest and non-VFR timelines render bit-identically.
    """
    validate_options(bitrate, channels)
    frames = _duration_frames(project)
    if frames <= 0:
        raise err("MEDIA", "project has no enabled clips; nothing to render",
                  location={"project_id": project.project_id},
                  suggestions=[{"op": "insert_clip", "track_id": "A1"}])

    target = Path(out)
    if target.suffix.lower() != ".wav" and target.suffix.lower() != ".m4a":
        target = target.with_suffix(".m4a")

    plan = compiler.compile_project(project, sequences, asset_meta=asset_meta)
    plan.audio_nodes = [n for n in plan.audio_nodes
                        if not n.params.get("overlay_audio", False)]
    if not plan.audio_nodes:
        raise err("MEDIA", "no usable audio in this project; audio-only export "
                  "needs at least one enabled audio clip",
                  location={"project_id": project.project_id},
                  suggestions=[{"op": "insert_clip", "track_id": "A1"},
                               {"audio_only": False}])
    if not usable_audio_nodes(project, assets, sequences, asset_meta=asset_meta):
        raise err("MEDIA", "audio clips reference missing source files; "
                  "relink the project before exporting sound",
                  location={"project_id": project.project_id},
                  suggestions=[{"tool": "project_maintain", "action": "relink"}])

    duration = _duration_seconds(frames, project)
    out_dur = float(duration)
    fps = project.timebase.fps_num / max(project.timebase.fps_den, 1)

    root = s.project_dir(project.project_id)
    cache = root / "renders" / "cache"
    tmp = root / "renders" / "_audio"
    cache.mkdir(parents=True, exist_ok=True)
    tmp.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)

    from vidcraft.render.transitions import applied_audio_crossfade_pairs

    applied_pairs = applied_audio_crossfade_pairs(project)
    opt_spans = [
        (tr.left_clip_id, tr.right_clip_id,
         int(tr.duration_frames) / fps)
        for tr in project.transitions
        if (tr.left_clip_id, tr.right_clip_id) in applied_pairs
    ]
    mixed = ffmpeg_backend._mix_audio_bed(
        s, plan, assets, fps, out_dur,
        duck=duck if duck is not None else (getattr(project, "audio_duck", None) or None),
        loudness=(loudness if loudness is not None
                  else (getattr(project, "audio_loudness", None) or None)),
        tmp=tmp, cache=cache, on_proc=on_proc, is_cancelled=is_cancelled,
        asset_meta=asset_meta,
        xfade_spans=opt_spans or None,
        audio_xfade_spans=opt_spans or None)
    if mixed is None:
        raise err("MEDIA", "the audio bed mixed down to nothing; check clip "
                  "assets, mute/solo state and ducking voice/music tracks",
                  location={"project_id": project.project_id})

    # Exact project duration: pad a short bed with silence, then trim.
    exact = f"{out_dur:.6f}"
    mixed = (mixed.filter("apad")
             .filter("atrim", duration=exact)
             .filter("asetpts", "PTS-STARTPTS"))
    audio_opts = ffmpeg_backend._aac_audio_opts(
        _audio_opts(target, bitrate, channels), ffmpeg_backend._ffmpeg_major(s))
    ffmpeg_backend._run_graph(
        ffmpeg.output(mixed, str(target), t=exact, **audio_opts),
        s, cwd=tmp, on_proc=on_proc, is_cancelled=is_cancelled)

    if not target.exists() or target.stat().st_size == 0:
        raise err("MEDIA", "audio export produced no output",
                  location={"out": str(target)})
    return target

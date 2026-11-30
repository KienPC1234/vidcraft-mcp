"""Compile Project -> RenderPlan. Pure function, no ffmpeg here.

The backend renders EXACTLY this plan (no second timeline walk), so there is
one place where editorial decisions become render decisions.
"""
from __future__ import annotations

from vidcraft.domain.models import Clip, Project
from vidcraft.render.ir import IRNode, RenderPlan


def _fps(p: Project) -> float:
    return p.timebase.fps_num / max(p.timebase.fps_den, 1)


def compile_project(p: Project) -> RenderPlan:
    nodes: list[IRNode] = []
    overlays: list[IRNode] = []
    audio: list[IRNode] = []
    has_text = False
    vtrack = next((t for t in p.tracks if t.type == "video"), None)
    vclips = sorted([c for c in (vtrack.clips if vtrack else []) if c.enabled],
                    key=lambda c: c.start_frame)
    cursor = 0
    for c in vclips:
        if c.start_frame > cursor:  # gaps are valid entities (master §9.5)
            nodes.append(IRNode(
                id=f"gap_{cursor}_{c.start_frame}", kind="gap",
                params={"fill": "black"},
                start_frame=cursor, duration_frames=c.start_frame - cursor,
            ))
        nodes.append(_video_node(p, c))
        cursor = c.start_frame + c.duration_frames

    for t in p.tracks:
        if t.type == "overlay":
            for c in sorted([c for c in t.clips if c.enabled], key=lambda c: c.start_frame):
                overlays.append(IRNode(
                    id=c.id, kind="overlay",
                    params={"asset_id": c.asset_id,
                            "motion": dict(c.motion or {}),
                            "transform": dict(c.transform or {})},
                    start_frame=c.start_frame, duration_frames=c.duration_frames,
                ))
        elif t.type == "audio":
            for c in sorted([c for c in t.clips if c.enabled], key=lambda c: c.start_frame):
                audio.append(IRNode(
                    id=c.id, kind="audio",
                    params={"asset_id": c.asset_id, "gain_db": c.gain_db,
                            "speed": c.speed, "track_id": t.id,
                            "eq": dict(c.eq or {}), "layout": c.audio_layout,
                            "fade_in_frames": c.fade_in_frames,
                            "fade_out_frames": c.fade_out_frames},
                    start_frame=c.start_frame, duration_frames=c.duration_frames,
                ))
        elif t.type == "text":
            has_text = any(c.enabled and c.text.strip() for c in t.clips)

    return RenderPlan(
        revision=p.revision, width=p.canvas.width, height=p.canvas.height,
        fps_num=p.timebase.fps_num, fps_den=p.timebase.fps_den,
        nodes=nodes + overlays + ([IRNode(id="captions", kind="text_ass")] if has_text else []),
        audio_nodes=audio,
    )


def _video_node(p: Project, c: Clip) -> IRNode:
    return IRNode(
        id=c.id, kind="video",
        params={
            "asset_id": c.asset_id,
            "src_in": c.src_in,
            "duration_frames": c.duration_frames,
            "speed": c.speed,
            "effects": [e.model_dump() for e in c.effects],
            "transform": dict(c.transform or {}),
            "motion": dict(c.motion or {}),
        },
        start_frame=c.start_frame, duration_frames=c.duration_frames,
    )


def video_segments(plan: RenderPlan) -> list[IRNode]:
    """Ordered V1 segments (video + gap) for concat. Single source of order."""
    return [n for n in plan.nodes if n.kind in ("video", "gap")]


def overlay_nodes(plan: RenderPlan) -> list[IRNode]:
    return [n for n in plan.nodes if n.kind == "overlay"]

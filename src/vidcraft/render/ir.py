"""Render IR: typed nodes compiled from timeline. M1 keeps image/video/audio/gap/cut.
Full DAG/cache per master §9 comes in M5 — IR shape is already forward-compatible."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

NodeKind = Literal["image", "video", "audio", "gap", "concat", "overlay", "text_ass", "mix",
                    "adjustment"]


class IRNode(BaseModel):
    id: str
    kind: NodeKind
    inputs: list[str] = []
    params: dict = {}
    start_frame: int = 0
    duration_frames: int = 0


class RenderPlan(BaseModel):
    revision: int
    width: int
    height: int
    fps_num: int = 30
    fps_den: int = 1
    nodes: list[IRNode] = []
    audio_nodes: list[IRNode] = []

"""Wave 9 preview contracts (frozen shared interface).

One project-level frame evaluator. The result is deliberately explicit about
backend, cache provenance, staleness and limitations so a client can never
mistake an approximation for the production render.

``frame_index`` addresses the RENDERED project timeline: the same clock as
``render_preview`` / ``render_export``. Overlap transitions fold the output
shorter than the authored clip placement, so this is not necessarily the
authored ``Clip.start_frame`` clock. ``authored_frame`` is reported when the
mapping is known.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class PreviewQuality(str, Enum):
    """Preview raster budget (longest edge), never timeline semantics.

    Everything is composed on the project canvas and only *then* scaled down,
    so a draft frame and a full frame show the same editorial content.
    """

    draft = "draft"
    standard = "standard"
    full = "full"


QUALITY_MAX_EDGE: dict[str, int] = {
    PreviewQuality.draft.value: 480,
    PreviewQuality.standard.value: 720,
    PreviewQuality.full.value: 0,  # 0 = native canvas
}


class PreviewPriority(str, Enum):
    interactive = "interactive"
    thumbnail = "thumbnail"
    background = "background"


class PreviewContext(BaseModel):
    """Per-request context (nothing secret, nothing filesystem-shaped)."""

    request_id: str = ""
    session_id: str = ""
    priority: PreviewPriority = PreviewPriority.interactive
    allow_v1_fallback: bool = True
    #: Refuse the (correct but potentially slow) full-v1-preview fallback.
    require_fast: bool = False
    #: Wait budget for one preview request (the service returns POLICY on
    #: timeout and cancels that request's job/worker operation; 120 s covers
    #: cold v1 reference renders on long/complex timelines).
    timeout_ms: int = Field(default=120_000, ge=100, le=600_000)


class CapabilityLimitation(BaseModel):
    """A named, recoverable reason a backend was not used or was reduced."""

    code: str
    message: str
    backend: str = ""


class ProjectFrameResult(BaseModel):
    """One evaluated project frame.

    ``png_bytes`` is excluded from ``model_dump`` (MCP responses carry a path
    and, only on explicit request, bounded base64). In-process callers read
    the attribute directly.
    """

    project_id: str
    revision: int
    current_revision: int
    frame_index: int
    timestamp_num: int
    timestamp_den: int
    timestamp_sec: float
    width: int
    height: int
    pixel_format: str = "rgb24"
    color_profile: str = "sdr-srgb"
    render_backend: str
    cache_hit: bool = False
    cache_key: str = ""
    quality: str = PreviewQuality.standard.value
    content_signature: str
    warnings: list[str] = Field(default_factory=list)
    limitations: list[CapabilityLimitation] = Field(default_factory=list)
    render_ms: float = 0.0
    stale: bool = False
    authored_frame: int | None = None
    #: Additive P09 renderer/fallback metadata: renderer, path (v2|v1),
    #: cache_hit, fallback_reason, v2_refusal_code.
    telemetry: dict[str, Any] = Field(default_factory=dict)
    #: Bounded PNG payload; excluded from serialization by default.
    png_bytes: bytes = Field(default=b"", exclude=True, repr=False)


class PreviewSessionState(BaseModel):
    session_id: str
    project_id: str
    revision: int = 0
    quality: str = PreviewQuality.standard.value
    created_at: float
    last_active: float
    requests: int = 0
    last_frame: int | None = None
    closed: bool = False


class FrameCacheEntry(BaseModel):
    key: str
    project_id: str
    revision: int
    frame_index: int
    quality: str
    width: int
    height: int
    render_backend: str
    content_signature: str
    png_sha256: str
    bytes: int
    created_at: float


class FrameCacheStats(BaseModel):
    entries: int = 0
    bytes: int = 0
    max_bytes: int = 0
    max_entries: int = 0
    memory_entries: int = 0
    hits: int = 0
    misses: int = 0
    invalid: int = 0
    evicted: int = 0
    project_entries: int = 0


PriorityName = Literal[
    "interactive_preview",
    "thumbnail_render",
    "background_preview",
    "final_export",
    "media_analysis",
    "asset_acquisition",
]

#: Lower number wins. Used by the scheduler; exported for tests/docs.
PRIORITY_ORDER: dict[str, int] = {
    "interactive_preview": 0,
    "thumbnail_render": 1,
    "background_preview": 2,
    "final_export": 3,
    "media_analysis": 4,
    "asset_acquisition": 5,
}

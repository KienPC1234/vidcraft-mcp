"""Preview application service: cache + sessions + priority scheduler.

MCP handlers stay thin: this module owns the process-local preview runtime,
keyed by workspace so tests and multi-workspace servers never share state.
Long previews run on the preview scheduler's single worker (separate from the
delivery job manager), so an active export cannot block a scrub request and a
scrub never preempts an export.
"""
from __future__ import annotations

import threading
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any

from vidcraft.domain.errors import err
from vidcraft.domain.models import Project
from vidcraft.preview.cache import PreviewFrameCache
from vidcraft.preview.contracts import (
    PreviewContext,
    PreviewPriority,
    ProjectFrameResult,
)
from vidcraft.preview.evaluator import render_project_frame
from vidcraft.preview.scheduler import PreviewCancelled, PreviewScheduler
from vidcraft.preview.session import PreviewSessionManager
from vidcraft.settings import Settings

_PRIORITY_MAP = {
    PreviewPriority.interactive.value: "interactive_preview",
    PreviewPriority.thumbnail.value: "thumbnail_render",
    PreviewPriority.background.value: "background_preview",
}


class PreviewService:
    def __init__(self, settings: Settings,
                 cache: PreviewFrameCache | None = None):
        self.settings = settings
        self.cache = cache or PreviewFrameCache(settings)
        self.scheduler = PreviewScheduler()
        self.sessions = PreviewSessionManager(self.scheduler)

    def frame(self, project: Project, assets: dict[str, Any], meta: dict,
              frame_index: int, *, quality: str,
              context: PreviewContext | None = None,
              trust_store: Any = None,
              sequences: dict[str, Project] | None = None,
              ) -> ProjectFrameResult:
        ctx = context or PreviewContext()
        # Latest-request-wins is scoped to an explicit session: stateless MCP
        # calls from independent agents must not cancel each other. A scrub
        # client opens a session (the transport passes ``session_id``) to get
        # latest-wins/coalescing for its own stream.
        stream_key = ctx.session_id
        timeout_sec = max(0.1, ctx.timeout_ms / 1000.0)
        if ctx.session_id:
            state = self.sessions.get(ctx.session_id)  # typed NOT_FOUND
            if state.closed:
                raise err("NOT_FOUND",
                          f"preview session {ctx.session_id} is closed",
                          location={"session_id": ctx.session_id})
            if state.project_id != project.project_id:
                raise err("SCHEMA",
                          "preview session belongs to a different project",
                          location={"session_id": ctx.session_id,
                                    "session_project": state.project_id,
                                    "project_id": project.project_id})

        def _work(cancel_event: threading.Event) -> ProjectFrameResult:
            return render_project_frame(
                self.settings, project, assets, meta, frame_index,
                quality=quality, context=ctx, cache=self.cache,
                trust_store=trust_store, sequences=sequences,
                cancel=cancel_event.is_set,
                expected_revision=project.revision)

        future = self.scheduler.submit(
            _work, priority=_PRIORITY_MAP.get(ctx.priority.value,
                                             "interactive_preview"),
            stream_key=stream_key, dedupe_key=ctx.request_id,
            estimate_sec=0.5,
            label=f"{project.project_id}:r{project.revision}:f{frame_index}")
        if ctx.session_id:
            self.sessions.touch(ctx.session_id, frame=frame_index,
                                revision=project.revision)
        try:
            return future.result(timeout=timeout_sec)
        except FutureTimeout as exc:
            # Cancel THIS job even for stateless calls: otherwise the single
            # preview worker stays busy with a timed-out render and the retry
            # queues behind it. Session latest-wins additionally supersedes
            # older pending/running work on submit.
            self.scheduler.cancel_future(future, reason="request timeout")
            raise err("POLICY",
                      f"preview did not finish within {ctx.timeout_ms} ms; "
                      "retry after the active frame completes",
                      location={"frame": frame_index, "quality": quality},
                      details={"timeout_ms": ctx.timeout_ms},
                      suggestions=[{
                          "hint": "cold v1 reference previews on long or complex "
                                  "timelines can take 30-90 s; retry after the "
                                  "reference finishes or pass timeout_ms up to "
                                  "600000"}]) from exc
        except PreviewCancelled as exc:
            raise err("POLICY",
                      f"preview request was superseded: {exc}",
                      location={"frame": frame_index},
                      suggestions=[{"hint": "request the latest frame again"}]
                      ) from exc
        except Exception as exc:  # noqa: BLE001 — map worker cancel to POLICY
            from vidcraft.storage.jobs import Cancelled as JobCancelled

            if isinstance(exc, JobCancelled):
                raise err("POLICY",
                          "preview render was cancelled",
                          location={"frame": frame_index},
                          suggestions=[{"hint": "if you were scrubbing or "
                                                "closed a session, request the "
                                                "latest frame again"}]) from exc
            raise

    def stats(self) -> dict[str, Any]:
        return {
            "cache": self.cache.stats().model_dump(mode="json"),
            "scheduler": self.scheduler.stats(),
            "sessions": self.sessions.stats(),
        }

    def close(self) -> None:
        self.sessions.shutdown()


_SERVICES: dict[str, PreviewService] = {}
_LOCK = threading.Lock()


def get_service(settings: Settings) -> PreviewService:
    key = str(settings.data_dir.resolve())
    with _LOCK:
        service = _SERVICES.get(key)
        if service is None:
            service = PreviewService(settings)
            _SERVICES[key] = service
        return service


def reset_services() -> None:
    """Test/CLI shutdown hook: stop every preview worker deterministically."""
    with _LOCK:
        services = list(_SERVICES.values())
        _SERVICES.clear()
    for service in services:
        service.close()

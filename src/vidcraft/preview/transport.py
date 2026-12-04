"""Narrow loopback preview transport (Wave 9D).

MCP stays the control plane. This optional local service exists only so an
interactive client can stream single-frame PNGs without one MCP call per
frame. It is deliberately minimal:

* binds ``127.0.0.1`` only (never ``0.0.0.0``/``::``),
* requires a per-start random bearer token (constant-time compare),
* exposes only ``/health``, ``/stats`` and ``/frame`` (query parameters are
  typed and bounded — there is no path, file, URL or project-browsing API),
* caps concurrent frame renders and response size,
* returns typed JSON errors for failures, never tracebacks or secrets,
* carries backend/cache/revision headers so a client cannot present a stale
  frame as current.

It is never started implicitly by the MCP server. A GUI/CLI client opts in.
For rapid scrubbing, open a session (`action="session_open"`) and pass its
``session_id`` on ``/frame``; the scheduler then applies latest-request-wins
within that stream without cancelling unrelated MCP callers."""
from __future__ import annotations

import json
import secrets
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from vidcraft.domain.errors import DomainError
from vidcraft.preview.contracts import (
    PreviewContext,
    PreviewPriority,
    PreviewQuality,
    ProjectFrameResult,
)

MAX_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_CONCURRENT_FRAMES = 2
TOKEN_HEADER = "X-VidCraft-Token"
_ALLOWED_QUERY = frozenset({"project_id", "revision", "frame", "quality",
                            "session_id", "inline"})


@dataclass(frozen=True)
class FrameQuery:
    project_id: str
    revision: int
    frame: int
    quality: str
    session_id: str = ""

    def context(self) -> PreviewContext:
        return PreviewContext(session_id=self.session_id,
                              priority=PreviewPriority.interactive)


def _json_error(handler: BaseHTTPRequestHandler, status: int,
                code: str, message: str) -> None:
    payload = json.dumps({"ok": False, "error": {"code": code,
                                                 "message": message}},
                         ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(payload)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(payload)


def _parse_query(raw: str) -> FrameQuery:
    parsed = parse_qs(raw, keep_blank_values=False)
    unknown = set(parsed) - _ALLOWED_QUERY
    if unknown:
        raise ValueError(f"unknown query parameter(s): {sorted(unknown)}")
    def one(name: str) -> str:
        values = parsed.get(name, [])
        if len(values) != 1:
            raise ValueError(f"query parameter {name!r} must appear once")
        return values[0]
    project_id = one("project_id")
    if not project_id or len(project_id) > 128:
        raise ValueError("invalid project_id")
    try:
        revision = int(one("revision"))
        frame = int(one("frame"))
    except ValueError as exc:
        raise ValueError("revision and frame must be integers") from exc
    if revision < 0 or frame < 0:
        raise ValueError("revision and frame must be >= 0")
    quality = one("quality") if "quality" in parsed else "standard"
    if quality not in {q.value for q in PreviewQuality}:
        raise ValueError("unknown quality")
    session_id = one("session_id") if "session_id" in parsed else ""
    if len(session_id) > 128:
        raise ValueError("invalid session_id")
    return FrameQuery(project_id=project_id, revision=revision, frame=frame,
                      quality=quality, session_id=session_id)


class PreviewTransport:
    """Owns a loopback HTTP server and a frame callback.

    ``frame_provider`` receives a :class:`FrameQuery` and returns a
    :class:`ProjectFrameResult`. ``stats_provider`` is optional and must
    return JSON-serializable data (no secrets).
    """

    def __init__(self, frame_provider: Callable[[FrameQuery], ProjectFrameResult],
                 *, stats_provider: Callable[[], dict] | None = None,
                 host: str = "127.0.0.1", port: int = 0,
                 token: str | None = None):
        if host not in ("127.0.0.1", "localhost"):
            raise ValueError("preview transport is loopback-only")
        self._provider = frame_provider
        self._stats = stats_provider
        self._token = token or secrets.token_urlsafe(32)
        self._sem = threading.BoundedSemaphore(MAX_CONCURRENT_FRAMES)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._host = host
        self._port = int(port)

    # -- lifecycle -------------------------------------------------------
    @property
    def token(self) -> str:
        return self._token

    @property
    def bound_port(self) -> int:
        if self._server is None:
            return 0
        return int(self._server.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self._host}:{self.bound_port}"

    def start(self) -> "PreviewTransport":
        if self._server is not None:
            return self
        transport = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "vidcraft-preview/1"

            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
                return  # never log request lines (tokens are headers only)

            def _authorized(self) -> bool:
                supplied = self.headers.get(TOKEN_HEADER, "")
                return bool(supplied) and secrets.compare_digest(
                    supplied, transport._token)

            def do_GET(self) -> None:  # noqa: N802 (stdlib API)
                parsed = urlparse(self.path)
                if parsed.path == "/health":
                    self._send_json({"ok": True, "service": "vidcraft-preview",
                                     "loopback": True})
                    return
                if parsed.path == "/stats":
                    if not self._authorized():
                        _json_error(self, 401, "UNAUTHORIZED", "missing token")
                        return
                    data = transport._stats() if transport._stats else {}
                    self._send_json({"ok": True, "data": data})
                    return
                if parsed.path != "/frame":
                    _json_error(self, 404, "NOT_FOUND", "unknown route")
                    return
                if not self._authorized():
                    _json_error(self, 401, "UNAUTHORIZED", "missing token")
                    return
                try:
                    query = _parse_query(parsed.query)
                except ValueError as exc:
                    _json_error(self, 400, "SCHEMA", str(exc))
                    return
                if not transport._sem.acquire(timeout=0.05):
                    _json_error(self, 503, "POLICY",
                                "preview transport is busy; retry")
                    return
                try:
                    result = transport._provider(query)
                except DomainError as exc:
                    payload = exc.payload
                    _json_error(self, 422, str(payload.get("code", "ERROR")),
                                str(payload.get("message", "preview failed")))
                    return
                except Exception:  # noqa: BLE001 — never leak tracebacks
                    _json_error(self, 500, "INTERNAL",
                                "preview failed (see server logs)")
                    return
                finally:
                    transport._sem.release()
                png = result.png_bytes
                if not png or len(png) > MAX_RESPONSE_BYTES:
                    _json_error(self, 500, "INTERNAL",
                                "preview image unavailable or too large")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-VidCraft-Revision",
                                 str(result.revision))
                self.send_header("X-VidCraft-Current-Revision",
                                 str(result.current_revision))
                self.send_header("X-VidCraft-Frame", str(result.frame_index))
                self.send_header("X-VidCraft-Backend", result.render_backend)
                self.send_header("X-VidCraft-Cache",
                                 "hit" if result.cache_hit else "miss")
                self.send_header("X-VidCraft-Stale",
                                 "true" if result.stale else "false")
                self.end_headers()
                self.wfile.write(png)

            def _send_json(self, payload: dict) -> None:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type",
                                 "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

        self._server = ThreadingHTTPServer((self._host, self._port), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="vidcraft-preview-http",
            daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)

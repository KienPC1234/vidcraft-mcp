"""Persistent preview sessions with deterministic idle expiry (Wave 9C/D).

A session is a small, explicit handle a local client keeps while scrubbing:
it binds a project/revision/quality, lets the scheduler implement
latest-request-wins per stream, and expires after inactivity so background
threads/decoders are released. Sessions never own project state.
"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any

from vidcraft.domain.errors import err
from vidcraft.preview.contracts import (
    PreviewQuality,
    PreviewSessionState,
)
from vidcraft.preview.scheduler import PreviewScheduler

DEFAULT_IDLE_SEC = 120.0
MAX_SESSIONS = 32


class PreviewSessionManager:
    def __init__(self, scheduler: PreviewScheduler | None = None, *,
                 idle_sec: float = DEFAULT_IDLE_SEC,
                 max_sessions: int = MAX_SESSIONS):
        self.scheduler = scheduler or PreviewScheduler()
        self._idle_sec = max(0.001, float(idle_sec))
        self._max_sessions = max(1, int(max_sessions))
        self._lock = threading.RLock()
        self._sessions: dict[str, PreviewSessionState] = {}

    @property
    def idle_sec(self) -> float:
        return self._idle_sec

    def open(self, project_id: str, *, revision: int = 0,
             quality: str = PreviewQuality.standard.value
             ) -> PreviewSessionState:
        if quality not in {q.value for q in PreviewQuality}:
            raise err("SCHEMA", f"unknown preview quality {quality!r}",
                      location={"quality": quality})
        with self._lock:
            self.close_expired()
            if len(self._sessions) >= self._max_sessions:
                # Evict the least recently used idle session deterministically.
                oldest = min(self._sessions.values(),
                             key=lambda st: (st.last_active, st.session_id))
                self.close(oldest.session_id)
                if len(self._sessions) >= self._max_sessions:
                    raise err("POLICY",
                              "preview session limit reached; close a session "
                              "before opening another",
                              location={"max_sessions": self._max_sessions},
                              suggestions=[{"action": "preview",
                                            "params": {"action": "session_close"}}])
            now = time.time()
            state = PreviewSessionState(
                session_id=f"ps_{uuid.uuid4().hex[:12]}", project_id=project_id,
                revision=int(revision), quality=quality, created_at=now,
                last_active=now)
            self._sessions[state.session_id] = state
            return state.model_copy()

    def touch(self, session_id: str, *, frame: int | None = None,
              revision: int | None = None) -> PreviewSessionState:
        with self._lock:
            state = self._sessions.get(session_id)
            if state is None or state.closed:
                raise err("NOT_FOUND", f"preview session {session_id} not found",
                          location={"session_id": session_id})
            state.last_active = time.time()
            state.requests += 1
            if frame is not None:
                state.last_frame = int(frame)
            if revision is not None:
                state.revision = int(revision)
            return state.model_copy()

    def get(self, session_id: str) -> PreviewSessionState:
        with self._lock:
            state = self._sessions.get(session_id)
            if state is None:
                raise err("NOT_FOUND", f"preview session {session_id} not found",
                          location={"session_id": session_id})
            return state.model_copy()

    def close(self, session_id: str) -> bool:
        with self._lock:
            state = self._sessions.pop(session_id, None)
            if state is None:
                return False
            state.closed = True
            self.scheduler.cancel_stream(session_id, reason="session closed")
            return True

    def close_expired(self) -> int:
        """Close sessions idle beyond the TTL; called on open and shutdown."""
        with self._lock:
            now = time.time()
            expired = [sid for sid, state in self._sessions.items()
                       if now - state.last_active >= self._idle_sec]
            for sid in expired:
                self.close(sid)
            return len(expired)

    def list(self) -> list[PreviewSessionState]:
        with self._lock:
            return [state.model_copy() for state in self._sessions.values()]

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "sessions": len(self._sessions),
                "idle_sec": self._idle_sec,
                "max_sessions": self._max_sessions,
                "items": [state.model_dump(mode="json")
                          for state in self._sessions.values()],
            }

    def shutdown(self) -> None:
        with self._lock:
            for sid in list(self._sessions):
                self.close(sid)
            self.scheduler.shutdown(wait=True)

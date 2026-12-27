"""Process-scoped session and proposal lifecycle for Simple MCP Mode.

Project files on disk remain the canonical source of truth. Sessions only hold
lightweight references (project_id, last_revision, bounded asset/job ids, and
TTL-bounded proposals) so parallel clients stay isolated and server restarts
never lose project state.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from vidcraft.domain.errors import err

DEFAULT_SESSION_TTL_SEC = 3600.0
DEFAULT_PROPOSAL_TTL_SEC = 900.0
DEFAULT_MAX_SESSIONS = 128
DEFAULT_MAX_PROPOSALS = 64
DEFAULT_MAX_REVISIONS_LOG = 128


def canonical_ops_hash(ops: list[dict[str, Any]]) -> str:
    """Compute canonical SHA-256 over normalized timeline operations."""
    payload = json.dumps(ops, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass
class PendingProposal:
    proposal_id: str
    session_id: str
    project_id: str
    base_revision: int
    ops: list[dict[str, Any]]
    ops_hash: str
    impact: dict[str, Any]
    summary: str
    created_clip_ids: list[str]
    created_at: float
    expires_at: float
    applied: bool = False
    applied_request_id: str = ""
    applied_result: dict[str, Any] | None = None


@dataclass
class RevisionNote:
    revision: int
    parent_revision: int
    session_id: str
    summary: str
    created_at: float


@dataclass
class SessionState:
    session_id: str
    project_id: str
    last_revision: int
    created_at: float
    last_active_at: float
    expires_at: float
    asset_ids: list[str] = field(default_factory=list)
    selected_clips: list[str] = field(default_factory=list)
    recent_jobs: list[str] = field(default_factory=list)
    last_summary: str = ""
    proposals: dict[str, PendingProposal] = field(default_factory=dict)

    def touch(self, now: float, ttl_sec: float) -> None:
        self.last_active_at = now
        self.expires_at = now + ttl_sec

    def record_assets(self, asset_ids: list[str]) -> None:
        seen = set(self.asset_ids)
        for aid in asset_ids:
            if aid and aid not in seen:
                self.asset_ids.append(aid)
                seen.add(aid)
        if len(self.asset_ids) > 200:
            self.asset_ids = self.asset_ids[-200:]

    def record_clips(self, clip_ids: list[str]) -> None:
        seen = set(self.selected_clips)
        for cid in clip_ids:
            if cid and cid not in seen:
                self.selected_clips.append(cid)
                seen.add(cid)
        if len(self.selected_clips) > 200:
            self.selected_clips = self.selected_clips[-200:]

    def record_job(self, job_id: str) -> None:
        if not job_id:
            return
        self.recent_jobs = [j for j in self.recent_jobs if j != job_id]
        self.recent_jobs.append(job_id)
        if len(self.recent_jobs) > 20:
            self.recent_jobs = self.recent_jobs[-20:]


class SessionManager:
    """Thread-safe, memory-bounded, process-scoped Simple MCP session store."""

    def __init__(
        self,
        *,
        session_ttl_sec: float = DEFAULT_SESSION_TTL_SEC,
        proposal_ttl_sec: float = DEFAULT_PROPOSAL_TTL_SEC,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        max_proposals_per_session: int = DEFAULT_MAX_PROPOSALS,
        clock: Any = time.monotonic,
    ) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, SessionState] = {}
        self._revision_log: dict[str, list[RevisionNote]] = {}
        self.session_ttl_sec = float(session_ttl_sec)
        self.proposal_ttl_sec = float(proposal_ttl_sec)
        self.max_sessions = int(max_sessions)
        self.max_proposals_per_session = int(max_proposals_per_session)
        self._clock = clock

    def _purge_expired_locked(self, now: float) -> None:
        expired = [sid for sid, st in self._sessions.items() if st.expires_at <= now]
        for sid in expired:
            del self._sessions[sid]
        for st in self._sessions.values():
            expired_props = [pid for pid, prop in st.proposals.items() if prop.expires_at <= now]
            for pid in expired_props:
                del st.proposals[pid]
        while len(self._sessions) > self.max_sessions:
            oldest_sid = min(self._sessions, key=lambda s: self._sessions[s].last_active_at)
            del self._sessions[oldest_sid]

    def open_session(
        self,
        project_id: str,
        revision: int,
        *,
        asset_ids: list[str] | None = None,
        summary: str = "",
    ) -> SessionState:
        with self._lock:
            now = float(self._clock())
            self._purge_expired_locked(now)
            sid = f"sess_{uuid.uuid4().hex[:12]}"
            state = SessionState(
                session_id=sid,
                project_id=project_id,
                last_revision=int(revision),
                created_at=now,
                last_active_at=now,
                expires_at=now + self.session_ttl_sec,
                last_summary=summary,
            )
            if asset_ids:
                state.record_assets(list(asset_ids))
            self._sessions[sid] = state
            return state

    def get_session(self, session_id: str) -> SessionState:
        with self._lock:
            now = float(self._clock())
            state = self._sessions.get(session_id)
            if state is None:
                raise err(
                    "NOT_FOUND",
                    f"Session {session_id!r} was not found or server restarted; project files on disk are preserved",
                    location={"session_id": session_id},
                    recoverable=True,
                    suggestions=[
                        {"action": "video_project", "params": {"action": "open"}},
                        {"action": "video_project", "params": {"action": "list"}},
                    ],
                )
            if state.expires_at <= now:
                del self._sessions[session_id]
                raise err(
                    "NOT_FOUND",
                    f"Session {session_id!r} expired; reopen project {state.project_id!r} to continue",
                    location={"session_id": session_id, "project_id": state.project_id},
                    recoverable=True,
                    suggestions=[
                        {
                            "action": "video_project",
                            "params": {"action": "open", "project_id": state.project_id},
                        }
                    ],
                )
            state.touch(now, self.session_ttl_sec)
            return state

    def close_session(self, session_id: str) -> bool:
        with self._lock:
            return self._sessions.pop(session_id, None) is not None

    def list_sessions(self, *, project_id: str = "") -> list[dict[str, Any]]:
        with self._lock:
            now = float(self._clock())
            self._purge_expired_locked(now)
            items = [
                {
                    "session_id": st.session_id,
                    "project_id": st.project_id,
                    "last_revision": st.last_revision,
                    "recent_jobs": list(st.recent_jobs[-5:]),
                    "pending_proposals": sum(1 for p in st.proposals.values() if not p.applied),
                }
                for st in self._sessions.values()
                if not project_id or st.project_id == project_id
            ]
            return items

    def update_revision(
        self,
        session_id: str | None,
        project_id: str,
        new_revision: int,
        *,
        parent_revision: int | None = None,
        summary: str = "",
        clip_ids: list[str] | None = None,
    ) -> None:
        with self._lock:
            now = float(self._clock())
            if session_id and session_id in self._sessions:
                st = self._sessions[session_id]
                if st.project_id == project_id:
                    st.last_revision = int(new_revision)
                    if summary:
                        st.last_summary = summary
                    if clip_ids:
                        st.record_clips(clip_ids)
                    st.touch(now, self.session_ttl_sec)
            if parent_revision is not None:
                notes = self._revision_log.setdefault(project_id, [])
                notes.append(
                    RevisionNote(
                        revision=int(new_revision),
                        parent_revision=int(parent_revision),
                        session_id=session_id or "",
                        summary=summary,
                        created_at=now,
                    )
                )
                if len(notes) > DEFAULT_MAX_REVISIONS_LOG:
                    self._revision_log[project_id] = notes[-DEFAULT_MAX_REVISIONS_LOG:]

    def revision_info(self, project_id: str, revision: int) -> RevisionNote | None:
        with self._lock:
            for note in reversed(self._revision_log.get(project_id, [])):
                if note.revision == int(revision):
                    return note
            return None

    def recent_revision_notes(self, project_id: str, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            notes = self._revision_log.get(project_id, [])
            return [
                {
                    "revision": n.revision,
                    "parent_revision": n.parent_revision,
                    "session_id": n.session_id,
                    "summary": n.summary,
                }
                for n in reversed(notes[-limit:])
            ]

    def store_proposal(
        self,
        session_id: str,
        project_id: str,
        *,
        base_revision: int,
        ops: list[dict[str, Any]],
        impact: dict[str, Any],
        summary: str,
        created_clip_ids: list[str],
    ) -> PendingProposal:
        with self._lock:
            state = self.get_session(session_id)
            if state.project_id != project_id:
                raise err(
                    "POLICY",
                    f"Session {session_id!r} belongs to project {state.project_id!r}, not {project_id!r}",
                    location={"session_id": session_id, "project_id": project_id},
                )
            now = float(self._clock())
            expired_props = [pid for pid, prop in state.proposals.items() if prop.expires_at <= now]
            for pid in expired_props:
                del state.proposals[pid]
            while len(state.proposals) >= self.max_proposals_per_session:
                oldest = min(state.proposals, key=lambda pid: state.proposals[pid].created_at)
                del state.proposals[oldest]
            pid = f"prop_{uuid.uuid4().hex[:12]}"
            prop = PendingProposal(
                proposal_id=pid,
                session_id=session_id,
                project_id=project_id,
                base_revision=int(base_revision),
                ops=ops,
                ops_hash=canonical_ops_hash(ops),
                impact=impact,
                summary=summary,
                created_clip_ids=list(created_clip_ids),
                created_at=now,
                expires_at=now + self.proposal_ttl_sec,
            )
            state.proposals[pid] = prop
            return prop

    def get_proposal(self, session_id: str, project_id: str, proposal_id: str) -> PendingProposal:
        with self._lock:
            state = self.get_session(session_id)
            if state.project_id != project_id:
                raise err(
                    "POLICY",
                    f"Session {session_id!r} is bound to {state.project_id!r}, not {project_id!r}",
                    location={"session_id": session_id, "project_id": project_id},
                )
            now = float(self._clock())
            prop = state.proposals.get(proposal_id)
            if prop is None:
                # Detect cross-session misuse explicitly before reporting missing.
                for other in self._sessions.values():
                    if proposal_id in other.proposals:
                        raise err(
                            "POLICY",
                            f"Proposal {proposal_id!r} belongs to another session",
                            location={"proposal_id": proposal_id, "session_id": session_id},
                            suggestions=[{"action": "video_edit", "params": {"mode": "propose"}}],
                        )
                raise err(
                    "NOT_FOUND",
                    f"Proposal {proposal_id!r} does not exist or server restarted; propose edits again",
                    location={"proposal_id": proposal_id, "project_id": project_id},
                    suggestions=[{"action": "video_edit", "params": {"mode": "propose"}}],
                )
            if prop.expires_at <= now:
                del state.proposals[proposal_id]
                raise err(
                    "CONFLICT",
                    f"Proposal {proposal_id!r} expired; generate a new proposal before applying",
                    location={"proposal_id": proposal_id, "project_id": project_id},
                    suggestions=[{"action": "video_edit", "params": {"mode": "propose"}}],
                )
            return prop

    def mark_proposal_applied(
        self,
        session_id: str,
        proposal_id: str,
        *,
        request_id: str,
        result: dict[str, Any],
    ) -> None:
        with self._lock:
            st = self._sessions.get(session_id)
            if st is None:
                return
            prop = st.proposals.get(proposal_id)
            if prop is None:
                return
            prop.applied = True
            prop.applied_request_id = request_id
            prop.applied_result = dict(result)

    def clear_all(self) -> None:
        """Reset all in-memory sessions (used in tests to simulate restart)."""
        with self._lock:
            self._sessions.clear()
            self._revision_log.clear()


SESSION_MANAGER = SessionManager()

__all__ = [
    "DEFAULT_MAX_PROPOSALS",
    "DEFAULT_MAX_SESSIONS",
    "DEFAULT_PROPOSAL_TTL_SEC",
    "DEFAULT_SESSION_TTL_SEC",
    "PendingProposal",
    "RevisionNote",
    "SessionManager",
    "SessionState",
    "SESSION_MANAGER",
    "canonical_ops_hash",
]

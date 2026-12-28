"""Domain error envelope. MCP never sees raw tracebacks (master §7.4)."""
from __future__ import annotations

import re
from typing import Any, Literal, TypedDict


class ErrorDetail(TypedDict, total=False):
    code: str
    message: str
    message_vi: str
    location: dict[str, Any]
    details: dict[str, Any]
    recoverable: bool
    suggestions: list[dict[str, Any]]


#: Stable machine-readable codes returned over MCP. Anything else is a bug:
#: unexpected failures are logged server-side and surfaced as INTERNAL with
#: a correlation id (see mcp/server._fail).
STABLE_CODES = frozenset({
    "SCHEMA", "CONFLICT", "NOT_FOUND", "OVERLAP", "POLICY", "PREFLIGHT",
    "UNSUPPORTED", "VCM_UNTRUSTED", "TRUST_STORE_CORRUPT", "MEDIA", "INTERNAL",
    "IDEMPOTENCY_CONFLICT", "INTERRUPTED", "HEADLESS_NO_DISPLAY", "SANDBOX_UNAVAILABLE",
    # Phase 4 asset discovery diagnostics.
    "PROVIDER_NOT_CONFIGURED", "PROVIDER_UNAVAILABLE", "QUOTA_EXCEEDED",
    "RATE_LIMITED", "REFERENCE_ONLY", "UNSUPPORTED_FILTER", "NO_MATCHES",
})

_SECRET_PATTERNS = (
    re.compile(r"(?i)(api[_-]?key|secret|token|password|bearer)\s*[:=]\s*\S+"),
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)https?://[^/\s]*:[^@/\s]*@[^\s]+"),
)


def scrub_secrets(text: str) -> str:
    """Remove key material before anything crosses the MCP boundary."""
    redacted = text
    for pat in _SECRET_PATTERNS:
        redacted = pat.sub("[redacted]", redacted)
    return redacted


class DomainError(Exception):
    def __init__(self, payload: ErrorDetail):
        super().__init__(payload.get("message", payload.get("code", "ERROR")))
        self.payload = payload

    def envelope(self) -> dict[str, Any]:
        return {"ok": False, "error": dict(self.payload)}


def require_revision(project_id: str, current_revision: int,
                     expected_revision: int | None) -> None:
    if expected_revision is not None and expected_revision != current_revision:
        raise err("CONFLICT", "Stale project revision",
                  location={"project_id": project_id},
                  details={"current_revision": current_revision,
                           "base_revision": expected_revision},
                  suggestions=[{"action": "timeline_get",
                                "params": {"project_id": project_id}}])


def err(
    code: str,
    message: str,
    message_vi: str = "",
    location: dict[str, Any] | None = None,
    details: dict[str, Any] | None = None,
    recoverable: bool = True,
    suggestions: list[dict[str, Any]] | None = None,
    locale: dict[str, str] | None = None,
) -> DomainError:
    """English `message` is canonical. `message_vi` is a legacy alias kept for
    backward compatibility; new localizations go in `locale` ({bcp47: text}).
    No locale is ever assumed — callers pick what to display."""
    payload: ErrorDetail = {
        "code": code,
        "message": message,
        "message_vi": message_vi or message,
        "location": location or {},
        "details": details or {},
        "recoverable": recoverable,
        "suggestions": suggestions or [],
    }
    if locale:
        payload["locale"] = dict(locale)  # type: ignore[typeddict-unknown-key]
    return DomainError(payload)


Severity = Literal["block", "fail", "warn"]

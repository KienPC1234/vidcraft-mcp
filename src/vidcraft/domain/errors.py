"""Domain error envelope. MCP never sees raw tracebacks (master §7.4)."""
from __future__ import annotations

from typing import Any, Literal, TypedDict


class ErrorDetail(TypedDict, total=False):
    code: str
    message: str
    message_vi: str
    location: dict[str, Any]
    details: dict[str, Any]
    recoverable: bool
    suggestions: list[dict[str, Any]]


class DomainError(Exception):
    def __init__(self, payload: ErrorDetail):
        super().__init__(payload.get("message", payload.get("code", "ERROR")))
        self.payload = payload

    def envelope(self) -> dict[str, Any]:
        return {"ok": False, "error": dict(self.payload)}


def err(
    code: str,
    message: str,
    message_vi: str = "",
    location: dict[str, Any] | None = None,
    details: dict[str, Any] | None = None,
    recoverable: bool = True,
    suggestions: list[dict[str, Any]] | None = None,
) -> DomainError:
    return DomainError(
        {
            "code": code,
            "message": message,
            "message_vi": message_vi or message,
            "location": location or {},
            "details": details or {},
            "recoverable": recoverable,
            "suggestions": suggestions or [],
        }
    )


Severity = Literal["block", "fail", "warn"]

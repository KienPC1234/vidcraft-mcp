"""Speech tool translation for the existing project jobs."""
from __future__ import annotations

from fastmcp.exceptions import ValidationError as ToolValidationError
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import ToolResult
from mcp.types import CallToolRequestParams
from pydantic import ValidationError

from vidcraft.ai.tts import TtsRequest
from vidcraft.app.speech import queue_speech
from vidcraft.mcp.contracts import SpeechSynthesizeIn
from vidcraft.settings import Settings

from .common import fail, fail_code, ok


class SpeechArgumentPrivacy(Middleware):
    """Redact FastMCP's input excerpts from speech argument validation errors."""

    async def on_call_tool(
        self,
        context: MiddlewareContext[CallToolRequestParams],
        call_next: CallNext[CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        try:
            return await call_next(context)
        except ToolValidationError:
            if context.message.name != "speech_synthesize":
                raise
            raise ToolValidationError(
                "Speech arguments did not match the request or voice profile schema"
            ) from None


def speech_synthesize_impl(settings: Settings, inp: SpeechSynthesizeIn) -> dict:
    try:
        if inp.profile is not None and inp.script is not None:
            profile = inp.profile
            request = TtsRequest(voice_id=profile.voice_id, spans=inp.script.spans,
                                 rate=profile.rate, lexicon=profile.lexicon)
        else:
            profile = None
            assert inp.request is not None
            request = inp.request
        job = queue_speech(settings, inp.project_id, request,
                           backend=profile.backend if profile else inp.backend or "auto", profile=profile)
        return ok(job, job["revision"], next_actions=["job_get"])
    except ValidationError:
        return fail_code("SCHEMA", "The speech script or voice profile failed validation")
    except Exception as exc:  # noqa: BLE001 — redact error details through the MCP envelope
        return fail(exc)

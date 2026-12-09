"""Protocols for pluggable AI backends.

A backend is a small object registered under a (kind, name) pair. It owns
availability probing and the actual inference call; the registry owns
selection, ordering and error messages. Keeping the protocol this thin is
what lets a local engine (faster-whisper, whisper.cpp, CLIP, a future ONNX
model) drop in without touching the MCP layer or the timeline.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable

    from vidcraft.ai.tts import TtsCapabilities, TtsRequest, TtsSpan


@runtime_checkable
class SttBackend(Protocol):
    """Speech-to-text backend contract.

    `transcribe` receives a 16 kHz mono WAV path (already extracted by the
    caller with the pinned ffmpeg) and returns a dict:
      {cues: [{start_ms, end_ms, text, words?}], model, backend, language?,
       words?, note?}
    It must not download weights and must raise DomainError for missing
    extras/models (NEEDS_EXTRA / NEEDS_MODEL / NEEDS_BINARY).
    """
    name: str
    priority: int
    requires: tuple[str, ...]
    description: str

    def available(self) -> bool: ...

    def transcribe(self, settings: Any, wav: str, opts: Any) -> dict: ...


@runtime_checkable
class EmbeddingBackend(Protocol):
    """Image/text embedding backend contract.

    `load` returns an opaque bundle cached by model_cache; `encode_images`
    and `encode_text` consume it and return unit-normalized float vectors
    (numpy) or lists of them. Backends must never normalize away the vector
    space identity: the caller keys caches by the model reference.
    """
    name: str
    priority: int
    requires: tuple[str, ...]
    description: str

    def available(self) -> bool: ...

    def load(self, settings: Any, opts: Any) -> Any: ...

    def encode_images(self, bundle: Any, images: list, opts: Any) -> list: ...

    def encode_text(self, bundle: Any, text: str, opts: Any) -> Any: ...


@runtime_checkable
class DetectBackend(Protocol):
    """Object detection backend contract.

    `load` returns an opaque bundle cached by model_cache; `detect` consumes
    RGB frames (PIL or numpy) and returns a list per frame of dicts:
      [{cls: str, conf: float, box: [x, y, w, h] (normalized 0..1)}]
    Class names are the model's own labels, lowercased by the caller.
    Boxes are measurements; tracking/reframing decisions belong to the
    reviewing agent. Backends must not download weights.
    """
    name: str
    priority: int
    requires: tuple[str, ...]
    description: str

    def available(self) -> bool: ...

    def load(self, settings: Any, opts: Any) -> Any: ...

    def detect(self, bundle: Any, images: list, opts: Any) -> list: ...


@runtime_checkable
class TtsBackend(Protocol):
    """Synthesize prepared speech to a private PCM WAV and return the engine version."""

    @property
    def capabilities(self) -> TtsCapabilities: ...

    def available(self) -> bool: ...

    def synthesize(
        self,
        request: TtsRequest,
        spans: tuple[TtsSpan, ...],
        destination: Path,
        *,
        on_proc: Callable[[subprocess.Popen | None], None] | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> str: ...

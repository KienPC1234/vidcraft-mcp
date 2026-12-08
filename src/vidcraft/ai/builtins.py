"""Built-in AI backends. Thin adapters over the existing media modules.

The inference code stays where it was (media/stt.py, media/semantic.py,
media/stt_cpp.py) so this refactor changes selection and options, not the
tested math. A plugin only needs to implement the same protocol.
"""
from __future__ import annotations

import importlib.util
import sys
from typing import Any

from vidcraft.ai.registry import Backend, Registry
from vidcraft.ai.tts_espeak import EspeakNgTts
from vidcraft.ai.tts_vieneu import VieneuTurboTts


def _has(mod: str) -> bool:
    try:
        return importlib.util.find_spec(mod) is not None
    except Exception:  # noqa: BLE001
        pass
    # An already-imported module (including a test double injected into
    # sys.modules) is usable even when find_spec cannot see it.
    try:
        return mod in sys.modules
    except Exception:  # noqa: BLE001
        return False


class FasterWhisperStt:
    name = "faster-whisper"
    priority = 100
    requires = ("faster_whisper",)
    description = ("faster-whisper/ctranslate2: CPU int8 everywhere, CUDA "
                   "float16 when the runtime probe succeeds")

    def available(self) -> bool:
        return _has("faster_whisper")

    def unavailable_reason(self) -> str:
        return "install the stt extra: uv sync --extra stt"

    def transcribe(self, settings: Any, wav: str, opts: Any) -> dict:
        from vidcraft.media import stt

        return stt.run_faster_whisper(settings, wav, opts)


class WhisperCppStt:
    name = "whisper.cpp"
    priority = 50
    requires = ()
    description = ("whisper.cpp external binary (CPU/CUDA/Vulkan builds are "
                   "user-provided; segment timings only)")

    def available(self) -> bool:
        try:
            from vidcraft.media import stt_cpp

            return stt_cpp.find_binary(None) is not None
        except Exception:  # noqa: BLE001
            return False

    def unavailable_reason(self) -> str:
        return ("set WHISPER_CPP_BIN to a whisper.cpp build (no model download "
                "is attempted)")

    def transcribe(self, settings: Any, wav: str, opts: Any) -> dict:
        from vidcraft.media import stt

        return stt.run_whisper_cpp(settings, wav, opts)


class OpenClipEmbedding:
    name = "open-clip"
    priority = 100
    requires = ("open_clip", "torch")
    description = ("OpenCLIP image/text embeddings (ViT-B-32 default; any "
                   "local checkpoint or cached pretrained tag)")

    def available(self) -> bool:
        return _has("open_clip") and _has("torch")

    def unavailable_reason(self) -> str:
        return "install the vision extra: uv sync --extra vision"

    def load(self, settings: Any, opts: Any):
        from vidcraft.media import semantic

        return semantic.run_load(settings, opts)

    def encode_images(self, bundle: Any, images: list, opts: Any) -> list:
        from vidcraft.media import semantic

        return semantic.run_encode_images(bundle, images, opts)

    def encode_text(self, bundle: Any, text: str, opts: Any):
        from vidcraft.media import semantic

        return semantic.run_encode_text(bundle, text, opts)


class UltralyticsDetect:
    name = "ultralytics"
    priority = 100
    requires = ("ultralytics",)
    description = ("Ultralytics YOLO object detection (local .pt only, e.g. "
                   "yolov8n; torch device auto|cpu|cuda)")

    def available(self) -> bool:
        return _has("ultralytics")

    def unavailable_reason(self) -> str:
        return ("install ultralytics (uv pip install ultralytics) and fetch "
                "weights explicitly: vidcraft models fetch --detect")

    def load(self, settings: Any, opts: Any):
        from vidcraft.media import detect

        return detect.run_load(settings, opts)

    def detect(self, bundle: Any, images: list, opts: Any) -> list:
        from vidcraft.media import detect

        return detect.run_detect(bundle, images, opts)


def register_defaults(reg: Registry) -> None:
    reg.register(Backend(kind="stt", name=FasterWhisperStt.name,
                         priority=FasterWhisperStt.priority,
                         requires=FasterWhisperStt.requires,
                         handler=FasterWhisperStt(),
                         description=FasterWhisperStt.description))
    reg.register(Backend(kind="stt", name=WhisperCppStt.name,
                         priority=WhisperCppStt.priority,
                         requires=WhisperCppStt.requires,
                         handler=WhisperCppStt(),
                         description=WhisperCppStt.description))
    reg.register(Backend(kind="embedding", name=OpenClipEmbedding.name,
                         priority=OpenClipEmbedding.priority,
                         requires=OpenClipEmbedding.requires,
                         handler=OpenClipEmbedding(),
                         description=OpenClipEmbedding.description))
    reg.register(Backend(kind="detect", name=UltralyticsDetect.name,
                         priority=UltralyticsDetect.priority,
                         requires=UltralyticsDetect.requires,
                         handler=UltralyticsDetect(),
                         description=UltralyticsDetect.description))

    reg.register(Backend(kind="tts", name="espeak-ng", priority=10, requires=(),
                         handler=EspeakNgTts(),
                         description="Local eSpeak NG formant voice for comparison"))

    reg.register(Backend(kind="tts", name="vieneu-turbo", priority=5, requires=("vieneu",),
                         handler=VieneuTurboTts(),
                         description="Optional offline VieNeu v3 Turbo neural preset (ONNX/CPU)"))

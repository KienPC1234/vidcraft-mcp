"""Local speech synthesis contracts and pronunciation preprocessing."""
from __future__ import annotations

import hashlib
import re
import tempfile
import unicodedata
import wave
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from vidcraft.domain.errors import err
from vidcraft.domain.language import normalize_tag
from vidcraft.storage.atomic import copy_file

_MAX_TEXT = 4000
_MAX_WAV = 64 * 1024 * 1024
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")]
Reading = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]


class TtsVoice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Identifier
    lang: str
    label: str


class TtsCapabilities(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    voices: tuple[TtsVoice, ...]
    locales: tuple[str, ...]
    model: str
    license: str
    source_url: str
    redistribution: str
    sample_rates: tuple[int, ...]
    device: Literal["cpu", "gpu", "either"]
    code_switching: Literal["none", "explicit_spans", "automatic"] = "none"
    streaming: bool = False
    voice_cloning: bool = False
    voice_design: bool = False
    ssml: bool = False
    ipa: bool = False
    word_timestamps: bool = False
    quality: Literal["comparison", "experimental", "production"]


class TtsSpan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str = Field(min_length=1, max_length=_MAX_TEXT)
    lang: str

    @field_validator("lang")
    @classmethod
    def _language(cls, value: str) -> str:
        return normalize_tag(value)

    @field_validator("text")
    @classmethod
    def _text(cls, value: str) -> str:
        if any(unicodedata.category(char) in {"Cc", "Cs"} and char not in "\r\n\t" for char in value):
            raise ValueError("speech text contains an unsupported control character")
        return value


class PronunciationOverride(BaseModel):
    """An approved literal reading, expressed in the declared span language."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Identifier
    version: int = Field(default=1, ge=1)
    term: Reading
    reading: Reading
    lang: str
    voice_id: Identifier | None = None
    approved: bool = False

    @field_validator("lang")
    @classmethod
    def _language(cls, value: str) -> str:
        return normalize_tag(value)

    @field_validator("term", "reading")
    @classmethod
    def _text(cls, value: str) -> str:
        return TtsSpan._text(value)


class TtsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    voice_id: Identifier
    spans: tuple[TtsSpan, ...] = Field(min_length=1, max_length=64)
    rate: float = Field(default=1.0, ge=0.5, le=2.0)
    lexicon: tuple[PronunciationOverride, ...] = Field(default=(), max_length=64)

    @model_validator(mode="after")
    def _bounded_and_unambiguous(self) -> TtsRequest:
        if sum(len(span.text) for span in self.spans) > _MAX_TEXT:
            raise ValueError(f"speech request exceeds {_MAX_TEXT} characters")
        if not any(span.text.strip() for span in self.spans):
            raise ValueError("speech text is blank")
        entries = [entry for entry in self.lexicon if entry.approved]
        keys = {(entry.lang, entry.voice_id, _term_key(entry.term)) for entry in entries}
        versions = {(entry.id, entry.version) for entry in entries}
        if len(keys) != len(entries) or len(versions) != len(entries):
            raise ValueError("duplicate approved pronunciation override")
        return self


class AppliedPronunciation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    span_index: int
    id: Identifier
    version: int


class TtsResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    path: Path
    sha256: str
    samples: int
    sample_rate: int
    channels: int
    backend: str
    model: str
    model_version: str
    voice_id: Identifier
    rate: float
    spans: tuple[TtsSpan, ...]
    pronunciation_overrides: tuple[AppliedPronunciation, ...]
    quality_warnings: tuple[str, ...] = ()


def _term_key(value: str) -> str:
    # Treat canonically equivalent dictionary keys as one entry.
    return unicodedata.normalize("NFC", value).casefold()


def prepare_speech(request: TtsRequest) -> tuple[tuple[TtsSpan, ...], tuple[AppliedPronunciation, ...]]:
    """Apply longest approved readings once, with profile entries taking precedence."""
    prepared = []
    total_size = 0
    used: dict[tuple[int, str, int], AppliedPronunciation] = {}
    for index, span in enumerate(request.spans):
        normalized = unicodedata.normalize("NFC", span.text)
        entries = [entry for entry in request.lexicon
                   if entry.approved and entry.lang == span.lang
                   and entry.voice_id in (None, request.voice_id)]
        by_term = {_term_key(entry.term): entry
                   for entry in sorted(entries, key=lambda entry: entry.voice_id is not None)}
        if by_term:
            folded_parts = []
            offsets = {0: 0}
            folded_offset = 0
            for source_offset, char in enumerate(normalized, 1):
                folded = char.casefold()
                folded_parts.append(folded)
                folded_offset += len(folded)
                offsets[folded_offset] = source_offset
            ordered = sorted(by_term, key=len, reverse=True)
            pattern = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, ordered)) + r")(?!\w)")
            pieces: list[str] = []
            source_end = 0
            for match in pattern.finditer("".join(folded_parts)):
                start, end = offsets.get(match.start()), offsets.get(match.end())
                if start is None or end is None:
                    continue
                entry = by_term[match.group()]
                pieces.extend((normalized[source_end:start], unicodedata.normalize("NFC", entry.reading)))
                source_end = end
                key = (index, entry.id, entry.version)
                used[key] = AppliedPronunciation(span_index=index, id=entry.id, version=entry.version)
            normalized = "".join([*pieces, normalized[source_end:]])
        total_size += len(normalized)
        if total_size > _MAX_TEXT:
            raise err("SCHEMA", f"Pronunciation overrides exceed the {_MAX_TEXT}-character speech limit")
        prepared.append(TtsSpan(text=normalized, lang=span.lang))
    return tuple(prepared), tuple(used.values())


def synthesize_speech(request: TtsRequest, destination: Path, *, backend: str = "auto") -> TtsResult:
    """Render into a private staging directory and atomically publish verified PCM."""
    from vidcraft.ai.base import TtsBackend
    from vidcraft.ai.registry import resolve

    selected = resolve("tts", backend)
    handler: TtsBackend = selected.handler
    if not isinstance(handler, TtsBackend):
        raise err("UNSUPPORTED", "The selected backend does not implement typed speech synthesis")
    capabilities = handler.capabilities
    if request.voice_id not in {voice.id for voice in capabilities.voices}:
        raise err("UNSUPPORTED", "Voice is unavailable for the selected speech backend",
                  suggestions=[{"voice_id": voice.id} for voice in capabilities.voices])
    if any(span.lang not in capabilities.locales for span in request.spans):
        raise err("UNSUPPORTED", "A language span is unsupported by the selected speech backend",
                  suggestions=[{"lang": tag} for tag in capabilities.locales])
    if len({span.lang for span in request.spans}) > 1 and capabilities.code_switching == "none":
        raise err("UNSUPPORTED", "The selected speech backend does not support code-switching")
    spans, overrides = prepare_speech(request)
    with tempfile.TemporaryDirectory(prefix="vidcraft-tts-") as tmp:
        wav_path = Path(tmp) / "speech.wav"
        version = handler.synthesize(request, spans, wav_path)
        try:
            if not 0 < wav_path.stat().st_size <= _MAX_WAV:
                raise ValueError("audio size exceeds the limit")
            with wave.open(str(wav_path), "rb") as reader:
                samples, rate, channels = reader.getnframes(), reader.getframerate(), reader.getnchannels()
                expected = samples * channels * reader.getsampwidth()
                if (samples <= 0 or rate not in capabilities.sample_rates or channels not in (1, 2)
                        or expected > _MAX_WAV):
                    raise ValueError("invalid audio format")
                remaining = samples
                while remaining:
                    frames = min(65_536, remaining)
                    if len(reader.readframes(frames)) != frames * channels * reader.getsampwidth():
                        raise ValueError("truncated audio")
                    remaining -= frames
            with wav_path.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            copy_file(wav_path, destination)
        except (OSError, EOFError, ValueError, wave.Error) as exc:
            raise err("MEDIA", "Speech output could not be verified and published") from exc
    warnings: tuple[str, ...] = ("comparison_voice",) if capabilities.quality == "comparison" else ()
    if capabilities.quality == "experimental":
        warnings += ("experimental_voice",)
    if len({span.lang for span in request.spans}) > 1 and capabilities.quality != "production":
        warnings += ("voice_continuity_unverified",)
    return TtsResult(path=destination, sha256=digest, samples=samples, sample_rate=rate,
                     channels=channels, backend=selected.name, model=capabilities.model,
                     model_version=version, voice_id=request.voice_id, rate=request.rate,
                     spans=request.spans, pronunciation_overrides=overrides, quality_warnings=warnings)

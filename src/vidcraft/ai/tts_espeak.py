"""Optional eSpeak NG preset voices for offline pronunciation comparison."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from html import escape
from pathlib import Path

from vidcraft.ai.tts import TtsCapabilities, TtsRequest, TtsSpan, TtsVoice
from vidcraft.domain.errors import err

_VOICE_ARGS = {"vi": "vi", "en-US": "en-us", "en-GB": "en-gb"}
_LANG_VOICE = {"vi-VN": "vi", "en": "en-GB", **{tag: tag for tag in _VOICE_ARGS}}
_CAPABILITIES = TtsCapabilities(
    voices=(
        TtsVoice(id="vi", lang="vi", label="Vietnamese (Northern)"),
        TtsVoice(id="en-US", lang="en-US", label="English (United States)"),
        TtsVoice(id="en-GB", lang="en-GB", label="English (United Kingdom)"),
    ),
    locales=tuple(_LANG_VOICE),
    model="espeak-ng-formant",
    license="GPL-3.0-or-later",
    source_url="https://github.com/espeak-ng/espeak-ng",
    redistribution="Requires a separately installed external binary and voice data",
    sample_rates=(22050,),
    device="cpu",
    code_switching="explicit_spans",
    quality="comparison",
)


class EspeakNgTts:
    capabilities = _CAPABILITIES

    def available(self) -> bool:
        return shutil.which("espeak-ng") is not None

    def unavailable_reason(self) -> str:
        return "install eSpeak NG separately and place espeak-ng on the local PATH"

    def synthesize(self, request: TtsRequest, spans: tuple[TtsSpan, ...], destination: Path) -> str:
        executable = shutil.which("espeak-ng")
        if executable is None:
            raise err("NEEDS_BINARY", "The eSpeak NG executable is unavailable")
        binary = str(Path(executable).resolve())
        voice = _VOICE_ARGS[request.voice_id]
        markup = ["<speak>"]
        for span in spans:
            voice_id = _LANG_VOICE[span.lang]
            # The unspecific English tag respects an explicitly selected English preset.
            if span.lang == "en" and request.voice_id in ("en-US", "en-GB"):
                voice_id = request.voice_id
            reading = escape(span.text)
            if voice_id == request.voice_id:
                markup.append(reading)
            else:
                markup.append(f'<voice xml:lang="{_VOICE_ARGS[voice_id]}">{reading}</voice>')
        markup.append("</speak>")
        # Do not pass environment credentials or an alternate voice-data path.
        env = {name: os.environ[name] for name in ("SystemRoot", "WINDIR") if name in os.environ}
        try:
            probe = subprocess.run([binary, "--version"], stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, timeout=5, check=True,
                                   env=env, cwd=destination.parent)
            version = re.match(rb"eSpeak NG text-to-speech:\s*([0-9]+(?:\.[0-9]+)+)",
                               probe.stdout[:128])
            if version is None:
                raise err("UNSUPPORTED", "The installed eSpeak NG engine version could not be identified")
            subprocess.run(
                [binary, "--stdin", "-b", "1", "-m", "-D", "-v", voice,
                 "-s", str(round(request.rate * 175)), "-w", str(destination)],
                input="".join(markup).encode("utf-8"), stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, check=True, timeout=30, env=env,
                cwd=destination.parent,
            )
        except subprocess.TimeoutExpired as exc:
            raise err("INTERRUPTED", "Local speech synthesis timed out") from exc
        except (OSError, subprocess.CalledProcessError) as exc:
            raise err("MEDIA", "The eSpeak NG engine could not synthesize speech") from exc
        return version.group(1).decode("ascii")

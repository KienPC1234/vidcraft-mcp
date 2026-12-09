"""Optional eSpeak NG preset voices for offline pronunciation comparison."""
from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from html import escape
from pathlib import Path
from typing import IO, Any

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


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "posix":
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()


def _run_espeak(
    cmd: list[str],
    *,
    env: dict[str, str],
    cwd: Path,
    timeout: float,
    stdin_bytes: bytes | None = None,
    capture_stdout: bool = False,
    on_proc: Callable[[subprocess.Popen | None], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> bytes:
    if cancel is not None and cancel():
        raise err("INTERRUPTED", "Local speech synthesis cancelled")
    with contextlib.ExitStack() as stack:
        stdin_handle: int | IO[Any] = subprocess.DEVNULL
        if stdin_bytes is not None:
            tmp_in = stack.enter_context(tempfile.TemporaryFile())
            tmp_in.write(stdin_bytes)
            tmp_in.seek(0)
            stdin_handle = tmp_in
        stdout_handle: int | IO[Any] = subprocess.DEVNULL
        tmp_out = None
        if capture_stdout:
            tmp_out = stack.enter_context(tempfile.TemporaryFile())
            stdout_handle = tmp_out

        proc = subprocess.Popen(
            cmd,
            stdin=stdin_handle,
            stdout=stdout_handle,
            stderr=subprocess.DEVNULL,
            env=env,
            cwd=cwd,
            shell=False,
            start_new_session=(os.name == "posix"),
            creationflags=(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0),
        )
        if on_proc is not None:
            with contextlib.suppress(Exception):
                on_proc(proc)
        try:
            deadline = time.monotonic() + timeout
            while True:
                if cancel is not None and cancel():
                    _kill_process_tree(proc)
                    proc.wait()
                    raise err("INTERRUPTED", "Local speech synthesis cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _kill_process_tree(proc)
                    proc.wait()
                    raise err("INTERRUPTED", "Local speech synthesis timed out")
                try:
                    proc.wait(timeout=min(0.05, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            if proc.returncode != 0:
                if cancel is not None and cancel():
                    raise err("INTERRUPTED", "Local speech synthesis cancelled")
                raise subprocess.CalledProcessError(proc.returncode, cmd)
            if tmp_out is not None:
                tmp_out.seek(0)
                return tmp_out.read(4096)
            return b""
        finally:
            if proc.poll() is None:
                _kill_process_tree(proc)
                with contextlib.suppress(OSError):
                    proc.wait()
            if on_proc is not None:
                with contextlib.suppress(Exception):
                    on_proc(None)


class EspeakNgTts:
    capabilities = _CAPABILITIES

    def available(self) -> bool:
        return shutil.which("espeak-ng") is not None

    def unavailable_reason(self) -> str:
        return "install eSpeak NG separately and place espeak-ng on the local PATH"

    def synthesize(
        self,
        request: TtsRequest,
        spans: tuple[TtsSpan, ...],
        destination: Path,
        *,
        on_proc: Callable[[subprocess.Popen | None], None] | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> str:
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
            probe_stdout = _run_espeak(
                [binary, "--version"],
                env=env,
                cwd=destination.parent,
                timeout=5,
                capture_stdout=True,
                on_proc=on_proc,
                cancel=cancel,
            )
            version = re.match(rb"eSpeak NG text-to-speech:\s*([0-9]+(?:\.[0-9]+)+)",
                               probe_stdout[:128])
            if version is None:
                raise err("UNSUPPORTED", "The installed eSpeak NG engine version could not be identified")
            _run_espeak(
                [binary, "--stdin", "-b", "1", "-m", "-D", "-v", voice,
                 "-s", str(round(request.rate * 175)), "-w", str(destination)],
                env=env,
                cwd=destination.parent,
                timeout=30,
                stdin_bytes="".join(markup).encode("utf-8"),
                on_proc=on_proc,
                cancel=cancel,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            raise err("MEDIA", "The eSpeak NG engine could not synthesize speech") from exc
        return version.group(1).decode("ascii")

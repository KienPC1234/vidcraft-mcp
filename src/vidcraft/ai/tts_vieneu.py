"""Opt-in VieNeu v3 Turbo CPU synthesis from an explicitly provisioned cache."""
from __future__ import annotations

import json
import os
import subprocess
import unicodedata
from pathlib import Path

from vidcraft.ai.tts import TtsCapabilities, TtsRequest, TtsSpan, TtsVoice
from vidcraft.domain.errors import err
from vidcraft.storage.store import sha256_file

_MODEL_REVISION = "61b85e3d937fbbacb387714180e8182823512523"
_CODEC_REVISION = "ceff0d0749bfb3fa2d61149794ec6feef0d1e1ae"
_SDK_VERSION = "3.8.3"
_MODEL_DIR = "models--pnnbao-ump--VieNeu-TTS-v3-Turbo"
_CODEC_DIR = "models--OpenMOSS-Team--MOSS-Audio-Tokenizer-Nano-ONNX"
_MODEL_HASHES = {
    "config.json": "17d89d414ee302a82db7b330bf57b4cdf8541569392119c81f552178cafcb79b",
    "tokenizer.json": "6cc6bcbe380b8c37bd9f2514e37c5dfa3e00e122c6e3125dae5c4afe48e39158",
    "vieneu_acoustic_cached.onnx": "f631e3387c788c3d8b9a5ac5df94952af5bc4c4d1049ff8a751e76a246fff2d4",
    "vieneu_backbone_shared.data": "c7c072193db33d0542457e2612c7272c44c4279d1cafaf0aa4c379964911db2f",
    "vieneu_decode_step.onnx": "bedc379cea61ea5d616312750d95ad3924e055856662d19187a889a5edc24ceb",
    "vieneu_prefill.onnx": "27f8b064f6b57b5448e95d095f1959588c005d614678045c2b97ecccf3b7a0f7",
    "vieneu_v3_heads.npz": "fb22484baa424bbb775133a6e5f0d00d6299b2b256fbe3312a864b85b9aed01e",
}
_CODEC_HASHES = {
    "codec_browser_onnx_meta.json": "3e291c883bb7d11ff2fe8e964e3e495519760358859f35c951254c7741592731",
    "moss_audio_tokenizer_decode_full.onnx": "0fbbafe3fd4afa2a019af5c5ced204af6e2d1db044fa40f021525d2aee95b4ac",
    "moss_audio_tokenizer_decode_shared.data": "e69d52e0f4e84ca27850557ee54face46632d3a5a16c89bd246c7c408466dcad",
    "moss_audio_tokenizer_decode_step.onnx": "9527c86a29e1837edec1f74db57d5eeaadb3a715af3382703566460afed25855",
    "moss_audio_tokenizer_encode.data": "aa751265b2bab2887eac224484546b194875aa7494b607115439b3dc6b228a2c",
    "moss_audio_tokenizer_encode.onnx": "eadea4a645abdcf98714c7aead122ee2ce7da6e080f9f80b977cd1ca8e19473a",
}
_CAPABILITIES = TtsCapabilities(
    voices=(TtsVoice(id="minh-quan", lang="vi", label="Minh Quân (VieNeu bilingual preset)"),),
    locales=("vi", "vi-VN", "en", "en-US"),
    model="pnnbao-ump/VieNeu-TTS-v3-Turbo",
    license="Apache-2.0",
    source_url=f"https://huggingface.co/pnnbao-ump/VieNeu-TTS-v3-Turbo/tree/{_MODEL_REVISION}",
    redistribution="Model, codec and preset are separately provisioned under Apache-2.0",
    sample_rates=(48000,),
    device="cpu",
    code_switching="automatic",
    quality="experimental",
)

# Kept in a worker because inference loads native libraries and may time out.
# Python isolated mode imports only from the configured interpreter's installation.
_CHECK_SDK = """
import sys
from importlib.metadata import PackageNotFoundError, version

try:
    compatible = version("vieneu") == sys.argv[1] and version("sea-g2p") == "0.10.0"
except PackageNotFoundError:
    compatible = False
if not compatible:
    sys.exit(2)
"""
_WORKER = _CHECK_SDK + r"""
import json
import logging
from pathlib import Path

logging.disable(logging.CRITICAL)
import numpy as np
import huggingface_hub
import onnxruntime
import soundfile as sf

codec_root = Path(sys.argv[3])
codec_files = frozenset(json.loads(sys.argv[4]))

# The pinned SDK exposes the graph directory but resolves the codec through
# Hugging Face. Resolve that call strictly from the verified codec snapshot.
def local_codec(repo_id, filename, **kwargs):
    if repo_id != "OpenMOSS-Team/MOSS-Audio-Tokenizer-Nano-ONNX" or filename not in codec_files:
        raise FileNotFoundError("VieNeu requested an unapproved model artifact")
    return str(codec_root / filename)

huggingface_hub.hf_hub_download = local_codec
from vieneu import Vieneu

text = json.load(sys.stdin)
output = Path(sys.argv[5])
engine = Vieneu(mode="v3turbo", backend="onnx", device="cpu", threads=2,
                backbone_repo=str(output.parent), onnx_dir=sys.argv[2])
np.random.seed(0)
audio = engine.infer(text, voice="Minh Quân", max_chars=180, batch_size=1)
if engine.sample_rate != 48000 or audio.ndim != 1 or not 0 < len(audio) <= 48000 * 300:
    sys.exit(3)
if not np.isfinite(audio).all() or not np.any(audio):
    sys.exit(3)
sf.write(str(output), audio, 48000, subtype="PCM_16")
output.with_suffix(".version").write_text(onnxruntime.__version__, encoding="ascii")
"""


def _installation() -> tuple[Path, Path] | None:
    python = Path(os.environ.get("VIDCRAFT_VIENEU_PYTHON", ""))
    cache = Path(os.environ.get("VIDCRAFT_VIENEU_HUB_CACHE", ""))
    if not (python.is_absolute() and python.is_file() and cache.is_absolute() and cache.is_dir()):
        return None
    model, codec = _checkpoints(cache)
    if not all((root / name).is_file() for root, hashes in (
        (model, _MODEL_HASHES), (codec, _CODEC_HASHES),
    ) for name in hashes):
        return None
    return python, cache.resolve()


def _checkpoints(cache: Path) -> tuple[Path, Path]:
    return (cache / _MODEL_DIR / "snapshots" / _MODEL_REVISION / "onnx_update",
            cache / _CODEC_DIR / "snapshots" / _CODEC_REVISION)


def _verify_checkpoint(cache: Path, root: Path, hashes: dict[str, str]) -> None:
    for name, expected in hashes.items():
        try:
            source = (root / name).resolve(strict=True)
            if not source.is_relative_to(cache) or not source.is_file() or sha256_file(source) != expected:
                raise ValueError
        except (OSError, ValueError, RuntimeError) as exc:
            raise err("POLICY", "A VieNeu checkpoint file did not match the pinned release",
                      location={"artifact": name}) from exc


def _worker_env() -> dict[str, str]:
    return {name: os.environ[name] for name in ("SystemRoot", "WINDIR") if name in os.environ}


def _sdk_available(python: Path) -> bool:
    try:
        subprocess.run(
            [str(python), "-I", "-c", _CHECK_SDK, _SDK_VERSION],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=5, env=_worker_env(), check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def _join_spans(spans: tuple[TtsSpan, ...]) -> str:
    """Prevent the automatic G2P frontend joining words across a language change."""
    pieces = [spans[0].text]
    for before, after in zip(spans, spans[1:]):
        left, right = before.text[-1], after.text[0]
        if (before.lang.split("-", 1)[0] != after.lang.split("-", 1)[0]
                and (left.isalnum() or unicodedata.category(left).startswith("M"))
                and right.isalnum()):
            pieces.append(" ")
        pieces.append(after.text)
    return "".join(pieces)


class VieneuTurboTts:
    capabilities = _CAPABILITIES

    def available(self) -> bool:
        installation = _installation()
        return installation is not None and _sdk_available(installation[0])

    def unavailable_reason(self) -> str:
        return ("configure VIDCRAFT_VIENEU_PYTHON and VIDCRAFT_VIENEU_HUB_CACHE "
                "with the supported SDK and pinned local model/codec revisions")

    def synthesize(self, request: TtsRequest, spans: tuple[TtsSpan, ...], destination: Path) -> str:
        if request.rate != 1.0:
            raise err("UNSUPPORTED", "VieNeu Turbo only supports the preset speaking rate")
        installation = _installation()
        if installation is None:
            raise err("NEEDS_EXTRA", self.unavailable_reason())
        python, cache = installation
        model, codec = _checkpoints(cache)
        _verify_checkpoint(cache, model, _MODEL_HASHES)
        _verify_checkpoint(cache, codec, _CODEC_HASHES)

        # The SDK reads text as UTF-8 and runs against the pinned local cache.
        # No proxy, credential, Python injection, or inherited model settings.
        env = _worker_env()
        env.update(HF_HOME=str(destination.parent),
                   HF_HUB_OFFLINE="1", HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
                   OPENBLAS_NUM_THREADS="2", OMP_NUM_THREADS="2", RAYON_NUM_THREADS="2")
        try:
            subprocess.run(
                [str(python), "-I", "-c", _WORKER, _SDK_VERSION, str(model), str(codec),
                 json.dumps(tuple(_CODEC_HASHES)), str(destination)],
                input=json.dumps(_join_spans(spans)).encode("ascii"),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                cwd=destination.parent, timeout=180, check=True,
            )
            with destination.with_suffix(".version").open("rb") as stream:
                runtime = stream.read(33).decode("ascii")
            if not 0 < len(runtime) <= 32 or not all(part.isdecimal() for part in runtime.split(".")):
                raise ValueError("invalid runtime version")
        except subprocess.TimeoutExpired as exc:
            raise err("INTERRUPTED", "VieNeu synthesis timed out") from exc
        except subprocess.CalledProcessError as exc:
            if exc.returncode == 2:
                raise err("NEEDS_EXTRA", "VieNeu requires SDK 3.8.3 and sea-g2p 0.10.0") from exc
            raise err("MEDIA", "VieNeu could not synthesize and verify audio") from exc
        except (OSError, ValueError) as exc:
            raise err("MEDIA", "VieNeu could not synthesize and verify audio") from exc
        return f"{_MODEL_REVISION}:{_CODEC_REVISION}:sdk-{_SDK_VERSION}:ort-{runtime}"

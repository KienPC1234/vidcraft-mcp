"""GTCRN speech enhancement over ONNX Runtime — no PyTorch at runtime.

GTCRN (Xiaobin-Rong/gtcrn, MIT) is a 48.2 K-parameter streaming model
(33 MMACs/s) that outperforms RNNoise on VCTK-DEMAND/DNS3. The wheel ships
an ONNX export (`resources/models/gtcrn/gtcrn.onnx`, produced once from the
upstream DNS3 checkpoint) so inference needs only `onnxruntime` + numpy.
Torch is NOT imported, installed, or downloaded at render time.

Signal contract: 16 kHz mono float32 in/out. The host resamples with the
pinned ffmpeg binary before/after (48 kHz project audio), so this module
never touches file I/O or codecs. STFT/ISTFT mirror torch defaults
(periodic sqrt-Hann 512/256, reflect padding, centered) — verified against
the upstream torch implementation (STFT max diff 3.9e-6, ONNX vs torch
stream 2.1e-5; `tests/test_audio_clean_gtcrn.py` pins a generated
reference).
"""
from __future__ import annotations

import functools
import hashlib
from pathlib import Path
from typing import Any

import numpy as np

from vidcraft.domain.errors import err

__all__ = [
    "SAMPLE_RATE",
    "VERSION",
    "available",
    "enhance",
    "enhance_stereo",
    "model_path",
    "model_sha256",
    "stft",
    "istft",
]

SAMPLE_RATE = 16000
N_FFT = 512
HOP = 256
VERSION = "gtcrn-onnx/1"
_MODEL_REL = "gtcrn/gtcrn.onnx"


def model_path() -> Path:
    from vidcraft.resources import packaged_model

    path = packaged_model(_MODEL_REL)
    if path is None or not path.is_file():
        raise err("NEEDS_EXTRA",
                  "the bundled GTCRN ONNX model is missing from this install",
                  location={"model": _MODEL_REL},
                  suggestions=[{"action": "reinstall",
                                "hint": "the model ships inside "
                                        "vidcraft/resources/models/gtcrn"}])
    return Path(path)


@functools.lru_cache(maxsize=1)
def model_sha256() -> str:
    return hashlib.sha256(model_path().read_bytes()).hexdigest()


def available() -> bool:
    """True when onnxruntime is importable and the model exists."""
    try:
        import onnxruntime  # noqa: F401
    except Exception:  # noqa: BLE001 - optional extra
        return False
    try:
        return model_path().is_file()
    except Exception:  # noqa: BLE001 - typed at call time
        return False


def _window() -> np.ndarray:
    n = np.arange(N_FFT, dtype=np.float64)
    return np.sqrt(0.5 - 0.5 * np.cos(2.0 * np.pi * n / N_FFT)).astype(
        np.float32)


def _reflect_pad(x: np.ndarray, pad: int) -> np.ndarray:
    if len(x) > pad:
        return np.pad(x, (pad, pad), mode="reflect")
    # Very short input: zero-pad instead of failing reflect requirements.
    return np.pad(x, (pad, pad), mode="constant")


def stft(x: np.ndarray) -> tuple[np.ndarray, int]:
    """Centered STFT matching ``torch.stft(x, 512, 256, 512, sqrt-hann)``.

    Returns ``(spec, frames)`` where ``spec`` is complex ``(frames, 257)``.
    """
    x = np.asarray(x, dtype=np.float32).reshape(-1)
    win = _window()
    padded = _reflect_pad(x, N_FFT // 2)
    frames = 1 + (len(padded) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(frames)[:, None]
    return np.fft.rfft(padded[idx] * win, n=N_FFT).astype(np.complex64), frames


def istft(spec: np.ndarray, length: int) -> np.ndarray:
    """Inverse of :func:`stft` (centered, same window); pads/trims to length."""
    win = _window()
    frames = np.fft.irfft(spec, n=N_FFT, axis=1).astype(np.float32)
    total = N_FFT + HOP * (len(frames) - 1)
    out = np.zeros(total, dtype=np.float32)
    norm = np.zeros(total, dtype=np.float32)
    for t in range(len(frames)):
        start = t * HOP
        out[start:start + N_FFT] += frames[t] * win
        norm[start:start + N_FFT] += win * win
    out = (out / np.maximum(norm, 1e-8)).astype(np.float32)
    pad = N_FFT // 2
    out = out[pad:len(out) - pad] if len(out) > 2 * pad else out
    if len(out) < length:
        out = np.pad(out, (0, length - len(out)))
    return out[:length].astype(np.float32)


@functools.lru_cache(maxsize=1)
def _session() -> Any:
    try:
        import onnxruntime as ort
    except Exception as exc:  # noqa: BLE001 - optional extra
        raise err("NEEDS_EXTRA",
                  "GTCRN cleanup needs onnxruntime (optional extra)",
                  location={"engine": "gtcrn"},
                  suggestions=[{"action": "install",
                                "hint": "uv sync --extra audio-ai"}]) from exc
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1  # deterministic, bounded on big hosts
    return ort.InferenceSession(str(model_path()), options,
                                providers=["CPUExecutionProvider"])


def _enhance_spec(spec: np.ndarray) -> np.ndarray:
    """Run the streaming model over an STFT; returns the enhanced spectrogram."""
    enh, _state = _enhance_spec_block(spec, _model_state())
    return enh


def _model_state() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Fresh streaming state (conv/tra/inter caches), as the model expects."""
    return (
        np.zeros((2, 1, 16, 16, 33), dtype=np.float32),
        np.zeros((2, 3, 1, 1, 16), dtype=np.float32),
        np.zeros((2, 1, 33, 16), dtype=np.float32),
    )


def _enhance_spec_block(
    spec: np.ndarray, state: tuple[np.ndarray, np.ndarray, np.ndarray],
) -> tuple[np.ndarray, tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Enhance one block of STFT frames, carrying the streaming state.

    The model is causal/streaming: running consecutive blocks through this
    helper with the returned state is exactly equivalent to one call over the
    concatenated frames (the state IS the stream history). No cross-fade is
    needed or applied.
    """
    sess = _session()
    conv, tra, inter = state
    frames = np.empty_like(spec)
    for t in range(spec.shape[0]):
        mix = np.stack([spec[t].real, spec[t].imag],
                       axis=-1)[None, :, None, :].astype(np.float32)
        enh, conv, tra, inter = sess.run(
            None, {"mix": mix, "conv_cache": conv, "tra_cache": tra,
                   "inter_cache": inter})
        frames[t] = enh[0, :, 0, 0] + 1j * enh[0, :, 0, 1]
    return frames, (conv, tra, inter)


def enhance(x: np.ndarray, *, block_frames: int = 2048) -> np.ndarray:
    """Enhance 16 kHz mono float32 audio; same length as the input.

    Bounded STFT/inference memory: frames are built and pushed through the
    model in blocks of ``block_frames`` (default 2048 ≈ 33 s of 16 kHz
    audio), and the inverse is overlap-added straight into the output. The
    result is exactly the full-frame computation — same frame order, same
    window, same OLA. The frame-index matrix and enhanced-spectrogram list
    are block-bounded; the padded input, output accumulator and norm arrays
    are still O(recording length) because this API returns the full array
    (a fully piped decode→model→encode path is the next step).
    """
    x = np.asarray(x, dtype=np.float32).reshape(-1)
    if len(x) == 0:
        return x
    if isinstance(block_frames, bool) or not isinstance(block_frames, int) \
            or block_frames <= 0:
        raise ValueError(f"block_frames must be a positive integer, "
                         f"got {block_frames!r}")
    win = _window()
    pad = N_FFT // 2
    padded = _reflect_pad(x, pad)
    total_frames = 1 + (len(padded) - N_FFT) // HOP
    total = N_FFT + HOP * (total_frames - 1)
    out = np.zeros(total, dtype=np.float32)
    norm = np.zeros(total, dtype=np.float32)
    state = _model_state()
    for start in range(0, total_frames, block_frames):
        count = min(block_frames, total_frames - start)
        idx = (np.arange(N_FFT)[None, :]
               + HOP * np.arange(start, start + count)[:, None])
        spec = np.fft.rfft(padded[idx] * win, n=N_FFT).astype(np.complex64)
        enh, state = _enhance_spec_block(spec, state)
        irf = np.fft.irfft(enh, n=N_FFT, axis=1).astype(np.float32)
        for t in range(count):
            pos = (start + t) * HOP
            out[pos:pos + N_FFT] += irf[t] * win
            norm[pos:pos + N_FFT] += win * win
    out = (out / np.maximum(norm, 1e-8)).astype(np.float32)
    out = out[pad:len(out) - pad] if len(out) > 2 * pad else out
    if len(out) < len(x):
        out = np.pad(out, (0, len(x) - len(out)))
    return out[:len(x)].astype(np.float32)


def enhance_stereo(left: np.ndarray, right: np.ndarray, *,
                   block_frames: int = 2048) -> tuple[np.ndarray,
                                                       np.ndarray]:
    """Enhance a stereo pair with one linked gain (preserves the image).

    The model runs once on the mid signal; the resulting real gain per
    time-frequency bin is applied to both channels, so inter-channel level
    and phase (the stereo image) are preserved instead of collapsing to
    dual mono. Mono material can use :func:`enhance` directly.

    Blocks are processed with carried model state and per-channel specs are
    built per block, so the STFT/inference intermediates stay block-bounded.
    The padded inputs and output/norm accumulators are O(length) (the API
    returns full-length arrays).
    """
    left = np.asarray(left, dtype=np.float32).reshape(-1)
    right = np.asarray(right, dtype=np.float32).reshape(-1)
    n = min(len(left), len(right))
    left, right = left[:n], right[:n]
    if n == 0:
        return left, right
    if isinstance(block_frames, bool) or not isinstance(block_frames, int) \
            or block_frames <= 0:
        raise ValueError(f"block_frames must be a positive integer, "
                         f"got {block_frames!r}")
    win = _window()
    pad = N_FFT // 2
    mid = 0.5 * (left + right)
    padded_mid = _reflect_pad(mid, pad)
    padded_l = _reflect_pad(left, pad)
    padded_r = _reflect_pad(right, pad)
    total_frames = 1 + (len(padded_mid) - N_FFT) // HOP
    total = N_FFT + HOP * (total_frames - 1)
    out_l = np.zeros(total, dtype=np.float32)
    out_r = np.zeros(total, dtype=np.float32)
    norm = np.zeros(total, dtype=np.float32)
    state = _model_state()
    for start in range(0, total_frames, block_frames):
        count = min(block_frames, total_frames - start)
        idx = (np.arange(N_FFT)[None, :]
               + HOP * np.arange(start, start + count)[:, None])
        spec_mid = np.fft.rfft(padded_mid[idx] * win,
                               n=N_FFT).astype(np.complex64)
        enh_mid, state = _enhance_spec_block(spec_mid, state)
        gain = np.abs(enh_mid) / (np.abs(spec_mid) + 1e-8)
        gain = np.clip(gain, 0.0, 4.0).astype(np.float32)
        spec_l = np.fft.rfft(padded_l[idx] * win, n=N_FFT).astype(
            np.complex64)
        spec_r = np.fft.rfft(padded_r[idx] * win, n=N_FFT).astype(
            np.complex64)
        irf_l = np.fft.irfft(spec_l * gain, n=N_FFT, axis=1).astype(
            np.float32)
        irf_r = np.fft.irfft(spec_r * gain, n=N_FFT, axis=1).astype(
            np.float32)
        for t in range(count):
            pos = (start + t) * HOP
            out_l[pos:pos + N_FFT] += irf_l[t] * win
            out_r[pos:pos + N_FFT] += irf_r[t] * win
            norm[pos:pos + N_FFT] += win * win
    denom = np.maximum(norm, 1e-8)

    def _finish(out: np.ndarray) -> np.ndarray:
        scaled = (out / denom).astype(np.float32)
        scaled = scaled[pad:len(scaled) - pad] if len(scaled) > 2 * pad \
            else scaled
        if len(scaled) < n:
            scaled = np.pad(scaled, (0, n - len(scaled)))
        return scaled[:n].astype(np.float32)

    return _finish(out_l), _finish(out_r)

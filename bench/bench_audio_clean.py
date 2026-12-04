"""Audio-clean quality benchmark: SI-SNR on synthesized speech + noise.

Usage: `uv run python bench/bench_audio_clean.py [--seconds 4]`.

Why synthetic: the repo forbids network fixtures and real clean/noise pairs
are large. espeak-ng provides a known clean reference; the noise bed is a
deterministic, amplitude-modulated pink/white mix (non-stationary), so the
SNR delta is a real measurement, not a claim. Run on your own recordings
for product decisions; numbers here are only comparable on this host.
"""
from __future__ import annotations

import argparse
import math
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

SAMPLE_RATE = 16000


def _run(cmd: list[str], *, text: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=text, timeout=300,
                          shell=False, check=True)


def _read_mono16(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as handle:
        if handle.getframerate() != SAMPLE_RATE:
            raise SystemExit(f"{path} is not {SAMPLE_RATE} Hz")
        raw = handle.readframes(handle.getnframes())
        if handle.getsampwidth() != 2:
            raise SystemExit(f"{path} is not s16le")
        return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


def _write_mono16(path: Path, x: np.ndarray) -> None:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes(np.clip(x * 32768.0, -32768, 32767)
                           .astype("<i2").tobytes())


def _speech(ffmpeg: str, out: Path, seconds: float) -> Path:
    """espeak-ng reference speech, resampled to 16 kHz mono."""
    espeak = shutil.which("espeak-ng") or shutil.which("espeak")
    if espeak:
        raw = out.with_suffix(".raw.wav")
        text = ("The quick brown fox jumps over the lazy dog. "
                "Speech cleanup should keep this sentence clear while the "
                "background noise disappears. Numbers: one two three four.")
        _run([espeak, "-v", "en", "-s", "150", "-w", str(raw), text])
        _run([ffmpeg, "-y", "-v", "error", "-i", str(raw),
              "-ar", str(SAMPLE_RATE), "-ac", "1", str(out)])
        raw.unlink(missing_ok=True)
    else:
        # Fallback: harmonic speech-like carrier with syllabic modulation.
        t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
        f0 = 120 + 15 * np.sin(2 * np.pi * 3 * t)
        phase = 2 * np.pi * np.cumsum(f0) / SAMPLE_RATE
        carrier = sum(np.sin(k * phase) / k for k in range(1, 8))
        syll = 0.5 + 0.5 * np.sin(2 * np.pi * 3.5 * t) ** 2
        _write_mono16(out, 0.3 * carrier * syll)
    x = _read_mono16(out)
    want = int(seconds * SAMPLE_RATE)
    if len(x) < want:
        x = np.pad(x, (0, want - len(x)))
    x = x[:want]
    _write_mono16(out, x)
    return out


def _noise(seconds: float, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(seconds * SAMPLE_RATE)
    white = rng.standard_normal(n).astype(np.float32)
    # Pink-ish tilt (first-order lowpass mix) + slow amplitude modulation.
    pink = np.empty_like(white)
    acc = 0.0
    for i, value in enumerate(white):
        acc = 0.995 * acc + 0.005 * value
        pink[i] = acc
    pink /= max(1e-9, float(np.sqrt((pink ** 2).mean())))
    t = np.arange(n) / SAMPLE_RATE
    env = 0.55 + 0.45 * np.sin(2 * np.pi * 0.7 * t) ** 2
    return (0.5 * white / max(1e-9, float(np.sqrt((white ** 2).mean())))
            + 0.8 * pink) * env


def _mix(clean: np.ndarray, noise: np.ndarray, snr_db: float) -> np.ndarray:
    n = min(len(clean), len(noise))
    clean, noise = clean[:n], noise[:n]
    p_sig = float((clean ** 2).mean())
    p_noise = float((noise ** 2).mean())
    scale = math.sqrt(p_sig / (p_noise * (10 ** (snr_db / 10))))
    return (clean + scale * noise).astype(np.float32)


def _align(est: np.ndarray, ref: np.ndarray,
           max_lag: int = 4000) -> tuple[np.ndarray, np.ndarray]:
    """Delay-align ``est`` to ``ref`` (FFT cross-correlation, bounded lag).

    Denoisers add algorithmic delay (arnndn/afftdn); comparing raw samples
    would punish them for phase, not quality. SI-SNR is computed after this
    alignment, which is standard practice for enhancement benchmarks.
    """
    n = min(len(est), len(ref))
    est, ref = est[:n].astype(np.float64), ref[:n].astype(np.float64)
    size = 1 << int(np.ceil(np.log2(2 * n)))
    corr = np.fft.irfft(np.fft.rfft(est, size)
                        * np.conj(np.fft.rfft(ref, size)), size)
    lags = np.arange(size)
    lags[lags > size // 2] -= size
    valid = np.abs(lags) <= max_lag
    lag = int(lags[valid][np.argmax(corr[valid])])
    if lag > 0:
        est = est[lag:]
        ref = ref[:len(est)]
    elif lag < 0:
        ref = ref[-lag:]
        est = est[:len(ref)]
    return est.astype(np.float32), ref.astype(np.float32)


def _si_snr(est: np.ndarray, ref: np.ndarray) -> float:
    n = min(len(est), len(ref))
    est, ref = est[:n], ref[:n]
    est = est - est.mean()
    ref = ref - ref.mean()
    alpha = float((est * ref).sum() / max(1e-12, (ref ** 2).sum()))
    target = alpha * ref
    noise = est - target
    ratio = float((target ** 2).sum() / max(1e-12, (noise ** 2).sum()))
    return 10.0 * math.log10(max(ratio, 1e-12))


def _rnnoise(ffmpeg: str, model: Path, src: Path, out: Path) -> None:
    _run([ffmpeg, "-y", "-v", "error", "-i", str(src), "-af",
          f"arnndn=m={model}", "-ar", str(SAMPLE_RATE), "-ac", "1",
          str(out)])


def _spectral(ffmpeg: str, src: Path, out: Path) -> None:
    _run([ffmpeg, "-y", "-v", "error", "-i", str(src), "-af",
          "afftdn=nr=27:nf=-50:tn=1", "-ar", str(SAMPLE_RATE), "-ac", "1",
          str(out)])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=6.0)
    parser.add_argument("--snr-db", type=float, default=5.0)
    args = parser.parse_args()
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    from vidcraft.render import audio_clean_gtcrn as gt
    from vidcraft.resources import packaged_model

    with tempfile.TemporaryDirectory(prefix="vidcraft-bench-clean-") as tmp:
        root = Path(tmp)
        clean_path = _speech(ffmpeg, root / "clean.wav", args.seconds)
        clean = _read_mono16(clean_path)
        mixed = _mix(clean, _noise(args.seconds), args.snr_db)
        mix_path = root / "mix.wav"
        _write_mono16(mix_path, mixed)
        rows = [("input", args.snr_db)]
        if gt.available():
            y = gt.enhance(mixed)
            a, b = _align(y, clean)
            rows.append(("gtcrn", _si_snr(a, b)))
        model = packaged_model("rnnoise/voice.rnnn")
        if model is not None and shutil.which("ffmpeg"):
            probe = subprocess.run([ffmpeg, "-hide_banner", "-filters"],
                                   capture_output=True, text=True)
            if "arnndn" in (probe.stdout or ""):
                out = root / "rnnoise.wav"
                _rnnoise(ffmpeg, model, mix_path, out)
                a, b = _align(_read_mono16(out), clean)
                rows.append(("rnnoise", _si_snr(a, b)))
        out = root / "spectral.wav"
        _spectral(ffmpeg, mix_path, out)
        a, b = _align(_read_mono16(out), clean)
        rows.append(("spectral", _si_snr(a, b)))

        print(f"seconds={args.seconds:g} input_snr={args.snr_db:g} dB "
              f"(synthetic espeak/pink-noise, deterministic)")
        for name, value in rows:
            delta = "" if name == "input" else f"  Δ {value - args.snr_db:+.2f} dB"
            print(f"  {name:<9} SI-SNR {value:6.2f} dB{delta}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""W8-06 / W8-07: GTCRN long-audio streaming, cache integrity, packaged models.

Blockwise inference must be *exactly* the full-frame computation (same
frames, same model state, same overlap-add), so there are no seams and no
duplicated/dropped samples. Cache entries are validated (truncated WAVs are
misses), and the bundled models must be present, hashed, and extracted
atomically.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path

import numpy as np
import pytest

from vidcraft.render import audio_clean_gtcrn as gt
from vidcraft.render import ffmpeg_backend as back
from vidcraft.render.cache_keys import hash_key
from vidcraft.resources import packaged_model
from vidcraft.settings import Settings

needs_ffmpeg = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="needs real ffmpeg/ffprobe")
needs_gtcrn = pytest.mark.skipif(
    not gt.available(), reason="GTCRN needs onnxruntime + bundled model")


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def _tone(tmp_path: Path, s: Settings, seconds: float = 2.0) -> Path:
    out = tmp_path / "tone.wav"
    subprocess.run(
        [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi", "-i",
         f"sine=frequency=220:duration={seconds}", "-ar", "48000", "-ac", "2",
         str(out)], check=True, capture_output=True, shell=False, timeout=60)
    return out


# ---------------------------------------------------------------------------
# Blockwise equivalence (no seams, exact length)
# ---------------------------------------------------------------------------


@needs_gtcrn
def test_blockwise_equals_full_frames() -> None:
    rng = np.random.default_rng(11)
    n = 37 * gt.HOP + 23  # several blocks and a partial final hop
    x = (rng.standard_normal(n) * 0.05).astype(np.float32)
    spec, _ = gt.stft(x)
    reference = gt.istft(gt._enhance_spec(spec), len(x))
    for block in (1, 3, 17, 32, 2048):
        got = gt.enhance(x, block_frames=block)
        assert got.shape == (n,)
        assert np.array_equal(got, reference), block


@needs_gtcrn
def test_blockwise_stereo_equals_full_frames() -> None:
    rng = np.random.default_rng(12)
    n = 23 * gt.HOP + 17
    left = (rng.standard_normal(n) * 0.05).astype(np.float32)
    right = (left * 0.8 + rng.standard_normal(n) * 0.005).astype(np.float32)
    spec_mid, _ = gt.stft(0.5 * (left + right))
    enh_mid = gt._enhance_spec(spec_mid)
    gain = np.clip(np.abs(enh_mid) / (np.abs(spec_mid) + 1e-8),
                   0.0, 4.0).astype(np.float32)
    ref_l = gt.istft(gt.stft(left)[0] * gain, n)
    ref_r = gt.istft(gt.stft(right)[0] * gain, n)
    for block in (1, 5, 2048):
        got_l, got_r = gt.enhance_stereo(left, right, block_frames=block)
        assert np.array_equal(got_l, ref_l), block
        assert np.array_equal(got_r, ref_r), block


def test_enhance_rejects_bad_block() -> None:
    x = np.zeros(1000, dtype=np.float32)
    for bad in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            gt.enhance(x, block_frames=bad)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Cache integrity (W8-06/W8-07)
# ---------------------------------------------------------------------------


def _write_wav(path: Path, seconds: float, channels: int = 2,
               rate: int = 48000) -> None:
    import soundfile as sf

    frames = int(seconds * rate)
    data = np.zeros((frames, channels), dtype=np.float32)
    sf.write(str(path), data, rate)


def test_clean_cache_validation(tmp_path: Path) -> None:
    good = tmp_path / "good.wav"
    _write_wav(good, 2.0)
    assert back._valid_clean_wav(good, 2.0)
    assert not back._valid_clean_wav(good, 5.0)  # wrong expected length
    truncated = tmp_path / "trunc.wav"
    truncated.write_bytes(good.read_bytes()[:64])
    assert not back._valid_clean_wav(truncated, 2.0)
    tiny = tmp_path / "tiny.wav"
    tiny.write_bytes(b"RIFF")
    assert not back._valid_clean_wav(tiny, 2.0)
    mono = tmp_path / "mono.wav"
    _write_wav(mono, 2.0, channels=1)
    assert not back._valid_clean_wav(mono, 2.0)
    wrong_rate = tmp_path / "rate.wav"
    _write_wav(wrong_rate, 2.0, rate=16000)
    assert not back._valid_clean_wav(wrong_rate, 2.0)
    assert not back._valid_clean_wav(tmp_path / "missing.wav", 2.0)
    # Header-valid but data-truncated: sf.info may still report the header
    # frame count, so the PCM byte-presence check must reject it.
    partial = tmp_path / "partial.wav"
    raw = good.read_bytes()
    partial.write_bytes(raw[:44] + raw[44:44 + (len(raw) - 44) // 2])
    assert not back._valid_clean_wav(partial, 2.0)


@needs_ffmpeg
@needs_gtcrn
def test_poisoned_clean_cache_is_rerendered(tmp_path: Path) -> None:
    import soundfile as sf

    s = _settings(tmp_path)
    tone = _tone(tmp_path, s, seconds=1.0)
    out = back._gtcrn_clean_window(s, tone, 0.0, 1.0,
                                   {"engine": "gtcrn", "strength": 1.0})
    assert out.is_file()
    assert sf.info(str(out)).samplerate == 48000
    # Truncate the cached result: the next call must re-render, not serve it.
    out.write_bytes(out.read_bytes()[:128])
    again = back._gtcrn_clean_window(s, tone, 0.0, 1.0,
                                     {"engine": "gtcrn", "strength": 1.0})
    assert again == out
    info = sf.info(str(again))
    assert info.samplerate == 48000 and info.channels == 2
    assert info.frames / info.samplerate == pytest.approx(1.0, abs=0.1)


@needs_ffmpeg
@needs_gtcrn
def test_clean_cache_key_invalidates_on_model_change(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = _settings(tmp_path)
    tone = _tone(tmp_path, s, seconds=0.5)
    first = back._gtcrn_clean_window(s, tone, 0.0, 0.5,
                                     {"engine": "gtcrn", "strength": 0.9})
    versions = iter([f"fake-model-{i}" for i in range(10)])
    monkeypatch.setattr(gt, "model_sha256", lambda: next(versions))
    second = back._gtcrn_clean_window(s, tone, 0.0, 0.5,
                                      {"engine": "gtcrn", "strength": 0.9})
    assert second != first
    assert second.is_file() and first.is_file()


def test_clean_cache_key_components() -> None:
    # The GTCRN key pins model hash, asset digest, window and parameters.
    base = hash_key("audio_clean_gtcrn", gt.VERSION, "model", "asset",
                    "0.000000", "1.000000", "0.8000", "0.00")
    changed = hash_key("audio_clean_gtcrn", gt.VERSION, "model2", "asset",
                       "0.000000", "1.000000", "0.8000", "0.00")
    assert base != changed


# ---------------------------------------------------------------------------
# Packaging / resource extraction (W8-07)
# ---------------------------------------------------------------------------


def test_bundled_models_present_and_hashed() -> None:
    onnx = packaged_model("gtcrn/gtcrn.onnx")
    rnnoise = packaged_model("rnnoise/voice.rnnn")
    assert onnx is not None and onnx.is_file() and onnx.stat().st_size > 1000
    assert rnnoise is not None and rnnoise.is_file()
    assert len(gt.model_sha256()) == 64
    assert gt.model_sha256() == gt.model_sha256()  # lru-cached, stable
    notice = packaged_model("gtcrn/NOTICE.md")
    assert notice is not None and "license" in notice.read_text(
        encoding="utf-8").lower()


class _FakeResource:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read_bytes(self) -> bytes:
        return self._data


def test_extract_to_cache_is_atomic_and_nested(monkeypatch,
                                               tmp_path: Path) -> None:
    from vidcraft import resources as res

    monkeypatch.setattr(res, "_cache_dir", lambda: tmp_path)
    payload = b"model-bytes" * 4096
    ref = _FakeResource(payload)
    results: list[Path] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            target = res._extract_to_cache(ref, "models/pack/model.onnx")
            assert target is not None
            results.append(target)
        except BaseException as exc:  # noqa: BLE001 - captured for assertion
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert len(results) == 8
    assert len({str(p) for p in results}) == 1
    target = results[0]
    assert target.read_bytes() == payload
    assert target.parent.name == "pack"  # nested path created
    assert not list(tmp_path.glob(".*tmp*"))  # no staging leftovers

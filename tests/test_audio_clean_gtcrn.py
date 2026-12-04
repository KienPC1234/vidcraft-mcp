"""GTCRN engine: ONNX Runtime, no torch, golden parity + real cleanup.

Fixture provenance: `tests/fixtures/audio/gtcrn/mix16k.wav` and
`ref_stream16k.wav` come from the upstream GTCRN repo (MIT) test pair
(`test_wavs/mix.wav`; the reference is the upstream *streaming* torch
output regenerated at pin time). The reference was produced by the
official implementation, not by this port.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import Canvas, Clip, Project, Timebase, Track
from vidcraft.render import audio_clean_gtcrn as gt
from vidcraft.render import audio_export
from vidcraft.render import executor_v2_video as v2v
from vidcraft.settings import Settings

FIX = Path(__file__).resolve().parent / "fixtures" / "audio" / "gtcrn"
needs_ffmpeg = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="needs real ffmpeg/ffprobe")
needs_onnx = pytest.mark.skipif(not gt.available(),
                                reason="onnxruntime/model not installed")


def _rd(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as handle:
        assert handle.getnchannels() == 1
        return np.frombuffer(handle.readframes(handle.getnframes()),
                             dtype="<i2").astype(np.float32) / 32768.0


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def _project(clip: Clip) -> Project:
    return Project(
        project_id="prj_gtcrn",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=320, height=180),
        tracks=[Track(id="A1", type="audio", clips=[clip])],
    )


def _mixed_wav(s: Settings, path: Path) -> Path:
    proc = subprocess.run(
        [s.ffmpeg_bin, "-y", "-v", "error",
         "-f", "lavfi", "-i", "sine=frequency=300:duration=1",
         "-f", "lavfi", "-i",
         "anoisesrc=color=white:amplitude=0.2:duration=3",
         "-f", "lavfi", "-i", "sine=frequency=300:duration=1",
         "-filter_complex",
         "[0:a]adelay=0|0[a0];[2:a]adelay=2000|2000[a2];"
         "[a0][a2]amix=inputs=2:normalize=0[tone];"
         "[tone][1:a]amix=inputs=2:normalize=0,volume=0.9",
         "-ar", "48000", "-ac", "2", str(path)],
        capture_output=True, text=True, timeout=120, shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    return path


def _mean_db(s: Settings, path: Path, start: float, dur: float) -> float:
    proc = subprocess.run(
        [s.ffmpeg_bin, "-hide_banner", "-ss", f"{start:.3f}", "-t",
         f"{dur:.3f}", "-i", str(path), "-af", "volumedetect",
         "-f", "null", "-"],
        capture_output=True, text=True, timeout=120, shell=False)
    match = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", proc.stderr)
    assert match, proc.stderr[-500:]
    return float(match.group(1))


def test_model_resource_and_notice() -> None:
    path = gt.model_path()
    assert path.is_file()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == \
        "03a7f565a57ef4aef6587c4c7fe3604933ac97ca0cd125c000a62fcd058098c5"
    from vidcraft.resources import packaged_model

    notice = packaged_model("gtcrn/NOTICE.md")
    assert notice is not None and notice.is_file()


@needs_onnx
def test_parity_with_upstream_streaming_reference() -> None:
    x = _rd(FIX / "mix16k.wav")
    ref = _rd(FIX / "ref_stream16k.wav")
    y = gt.enhance(x)
    n = min(len(y), len(ref))
    a, b = y[:n], ref[:n]
    assert float(np.corrcoef(a, b)[0, 1]) > 0.99999
    assert float(np.abs(a - b).max()) < 1e-3
    assert float(np.sqrt(((a - b) ** 2).mean())) < 1e-4


@needs_ffmpeg
@needs_onnx
def test_gtcrn_end_to_end_removes_noise_gap(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    src = _mixed_wav(s, tmp_path / "mixed.wav")

    def _clip(clean: dict | None = None) -> Clip:
        return Clip(id="a1", asset_id="bed", track_id="A1",
                    start_frame=0, duration_frames=90,
                    src_in=0, src_out=90,
                    audio_clean=clean or {})

    dry_path = tmp_path / "dry.m4a"
    audio_export.render_audio_only(s, _project(_clip()), {"bed": src},
                                   dry_path)
    clean_path = tmp_path / "clean.m4a"
    audio_export.render_audio_only(
        s, _project(_clip({"engine": "gtcrn", "strength": 1.0})),
        {"bed": src}, clean_path)
    drop = (_mean_db(s, dry_path, 1.0, 0.9)
            - _mean_db(s, clean_path, 1.0, 0.9))
    assert drop > 8.0, f"GTCRN left the noise gap at {drop} dB"
    assert _mean_db(s, clean_path, 0.2, 0.5) > -60.0


@needs_ffmpeg
@needs_onnx
def test_second_render_uses_the_model_cache(tmp_path: Path,
                                            monkeypatch) -> None:
    s = _settings(tmp_path)
    src = _mixed_wav(s, tmp_path / "mixed.wav")
    project = _project(Clip(id="a1", asset_id="bed", track_id="A1",
                            start_frame=0, duration_frames=30,
                            src_in=0, src_out=30,
                            audio_clean={"engine": "gtcrn",
                                         "strength": 1.0}))
    audio_export.render_audio_only(s, project, {"bed": src},
                                   tmp_path / "one.m4a")

    def _boom(_x):
        raise AssertionError("cache hit must not rerun the model")

    monkeypatch.setattr(gt, "enhance", _boom)
    audio_export.render_audio_only(s, project, {"bed": src},
                                   tmp_path / "two.m4a")
    assert (tmp_path / "two.m4a").is_file()
    cache = list((Path(s.shared_cache_dir) / "audio_clean").glob("*.wav"))
    assert cache, "expected a cached cleaned wav"


@needs_ffmpeg
def test_missing_runtime_is_needs_extra(tmp_path: Path, monkeypatch) -> None:
    s = _settings(tmp_path)
    src = _mixed_wav(s, tmp_path / "mixed.wav")
    monkeypatch.setattr(gt, "available", lambda: False)
    with pytest.raises(DomainError) as exc:
        audio_export.render_audio_only(
            s, _project(Clip(id="a1", asset_id="bed", track_id="A1",
                             start_frame=0, duration_frames=30,
                             src_in=0, src_out=30,
                             audio_clean={"engine": "gtcrn"})),
            {"bed": src}, tmp_path / "x.m4a")
    assert exc.value.payload["code"] == "NEEDS_EXTRA"


@needs_ffmpeg
@needs_onnx
def test_constant_speed_is_supported(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    src = _mixed_wav(s, tmp_path / "mixed.wav")
    def _render(clip: Clip, out: Path) -> Path:
        return audio_export.render_audio_only(s, _project(clip),
                                              {"bed": src}, out)

    fast = _render(Clip(id="a1", asset_id="bed", track_id="A1",
                        start_frame=0, duration_frames=90,
                        src_in=0, src_out=180, speed=2.0,
                        audio_clean={"engine": "gtcrn", "strength": 1.0}),
                   tmp_path / "fast.m4a")
    info = v2v.probe_streams(s, fast)
    assert abs(float(info["duration"]) - 3.0) < 0.2
    assert _mean_db(s, fast, 0.5, 0.7) > -60.0


@needs_ffmpeg
@needs_onnx
def test_speed_curve_is_supported(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    src = _mixed_wav(s, tmp_path / "mixed.wav")
    project = _project(Clip(id="a1", asset_id="bed", track_id="A1",
                            start_frame=0, duration_frames=30,
                            src_in=0, src_out=60,
                            speed_curve=[{"frame": 0, "rate": 1.0},
                                         {"frame": 15, "rate": 2.0}],
                            audio_clean={"engine": "gtcrn"}))
    out = audio_export.render_audio_only(s, project, {"bed": src},
                                         tmp_path / "ramp.wav")
    info = v2v.probe_streams(s, out)
    assert abs(float(info["duration"]) - 1.0) < 0.15
    assert _mean_db(s, out, 0.2, 0.5) > -60.0


def _stereo_wav(s: Settings, path: Path) -> Path:
    """Tone panned hard left + white noise on both channels."""
    proc = subprocess.run(
        [s.ffmpeg_bin, "-y", "-v", "error",
         "-f", "lavfi", "-i", "sine=frequency=300:duration=3",
         "-f", "lavfi", "-i",
         "anoisesrc=color=white:amplitude=0.2:duration=3",
         "-filter_complex",
         "[1:a]pan=stereo|c0=c0|c1=c0[noise];"
         "[0:a]volume=0.6,pan=stereo|c0=c0|c1=0*c0[tone];"
         "[noise][tone]amix=inputs=2:normalize=0,volume=0.9",
         "-ar", "48000", "-ac", "2", str(path)],
        capture_output=True, text=True, timeout=120, shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    with wave.open(str(path), "rb") as handle:
        raw = np.frombuffer(handle.readframes(handle.getnframes()),
                            dtype="<i2").astype(np.float32)
        stereo = raw.reshape(-1, 2)
    assert abs(float(np.corrcoef(stereo[:, 0], stereo[:, 1])[0, 1])) < 0.99, (
        "fixture channels must differ (tone is panned hard left)")
    return path


def _channel_db(s: Settings, path: Path, channel: int) -> float:
    proc = subprocess.run(
        [s.ffmpeg_bin, "-hide_banner", "-i", str(path), "-af",
         f"pan=mono|c0=c{channel},volumedetect", "-f", "null", "-"],
        capture_output=True, text=True, timeout=120, shell=False)
    match = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", proc.stderr)
    assert match, proc.stderr[-500:]
    return float(match.group(1))


def test_linked_gain_preserves_stereo_image(monkeypatch) -> None:
    # Unit property: the same real gain is applied to both channels, so the
    # inter-channel difference scales but its shape (the image) is intact.
    rng = np.random.default_rng(3)
    left = rng.standard_normal(8000).astype(np.float32) * 0.1
    right = rng.standard_normal(8000).astype(np.float32) * 0.1
    monkeypatch.setattr(
        gt, "_enhance_spec_block",
        lambda spec, state: ((spec * 0.5).astype(np.complex64), state))
    out_l, out_r = gt.enhance_stereo(left, right)
    expected = 0.5 * (left - right)
    got = out_l - out_r
    # Ignore the last STFT window: per-channel ISTFT pads its tail to length,
    # which is a boundary artifact, not an image change.
    n = len(got) - 512
    assert float(np.abs(got[:n] - expected[:n]).max()) < 5e-3


@needs_ffmpeg
@needs_onnx
def test_stereo_end_to_end_keeps_channels_distinct(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    src = _stereo_wav(s, tmp_path / "stereo.wav")
    project = _project(Clip(id="a1", asset_id="bed", track_id="A1",
                            start_frame=0, duration_frames=90,
                            src_in=0, src_out=90,
                            audio_clean={"engine": "gtcrn",
                                         "strength": 1.0}))
    clean_path = tmp_path / "clean.wav"
    audio_export.render_audio_only(s, project, {"bed": src}, clean_path)
    dry_path = tmp_path / "dry.wav"
    audio_export.render_audio_only(
        s, _project(Clip(id="a1", asset_id="bed", track_id="A1",
                         start_frame=0, duration_frames=90,
                         src_in=0, src_out=90)), {"bed": src}, dry_path)
    # Both channels lose noise (mid-driven linked gain) but stay distinct:
    # the output must not collapse to dual mono.
    right_drop = _channel_db(s, dry_path, 1) - _channel_db(s, clean_path, 1)
    left_drop = _channel_db(s, dry_path, 0) - _channel_db(s, clean_path, 0)
    assert right_drop > 6.0 and left_drop > 6.0
    with wave.open(str(clean_path), "rb") as handle:
        raw = np.frombuffer(handle.readframes(handle.getnframes()),
                            dtype="<i2").astype(np.float32)
    stereo = raw.reshape(-1, 2)
    assert abs(float(np.corrcoef(stereo[:, 0], stereo[:, 1])[0, 1])) < 0.99

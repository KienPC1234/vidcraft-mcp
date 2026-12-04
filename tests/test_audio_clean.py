"""Speech cleanup: `set_audio_clean` (RNNoise + spectral), v1 only.

The RNNoise model ships in the wheel (`resources/models/rnnoise/voice.rnnn`,
public-domain per upstream); FFmpeg's `arnndn` runs it on the CPU with no
Python ML dependency. Spectral cleanup uses `afftdn`. The v2 bridge refuses
both (no v2 stage), so the encoder never silently drops the setting.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from vidcraft.domain.errors import DomainError
from vidcraft.domain.models import (
    Canvas,
    Clip,
    Project,
    Timebase,
    Track,
)
from vidcraft.domain.operations import SetAudioClean
from vidcraft.render import audio_export
from vidcraft.render import ffmpeg_backend as be
from vidcraft.render import lowering as _lowering
from vidcraft.render.plan_to_slice import plan_to_slice
from vidcraft.settings import Settings
from vidcraft.timeline.handlers.coordinator import apply_ops

needs_ffmpeg = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="needs real ffmpeg/ffprobe")


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "ws")


def _project(clip: Clip) -> Project:
    return Project(
        project_id="prj_clean",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=320, height=180),
        tracks=[Track(id="A1", type="audio", clips=[clip])],
    )


def _noise_wav(s: Settings, path: Path, *, mixed: bool = False) -> Path:
    """White-noise bed; ``mixed`` adds 300 Hz bursts around a silent gap."""
    if not mixed:
        cmd = [s.ffmpeg_bin, "-y", "-v", "error", "-f", "lavfi",
               "-i", "anoisesrc=color=white:amplitude=0.3:duration=2",
               "-ar", "48000", "-ac", "2", str(path)]
    else:
        cmd = [s.ffmpeg_bin, "-y", "-v", "error",
               "-f", "lavfi", "-i", "sine=frequency=300:duration=1",
               "-f", "lavfi", "-i",
               "anoisesrc=color=white:amplitude=0.2:duration=3",
               "-f", "lavfi", "-i", "sine=frequency=300:duration=1",
               "-filter_complex",
               "[0:a]adelay=0|0[a0];[2:a]adelay=2000|2000[a2];"
               "[a0][a2]amix=inputs=2:normalize=0[tone];"
               "[tone][1:a]amix=inputs=2:normalize=0,volume=0.9",
               "-ar", "48000", "-ac", "2", str(path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                          shell=False)
    assert proc.returncode == 0, proc.stderr[-500:]
    return path


def _clip(source: Path, **kwargs) -> Clip:
    return Clip(id="a1", asset_id="bed", track_id="A1", start_frame=0,
                duration_frames=60, src_in=0, src_out=60, **kwargs)


def _mean_db(s: Settings, path: Path, *, start: float | None = None,
             dur: float | None = None) -> float:
    cmd = [s.ffmpeg_bin, "-hide_banner"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}", "-t", f"{dur or 1.0:.3f}"]
    cmd += ["-i", str(path), "-af", "volumedetect", "-f", "null", "-"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                          shell=False)
    match = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", proc.stderr)
    assert match, proc.stderr[-500:]
    return float(match.group(1))


def _render(s: Settings, project: Project, src: Path, out: Path) -> Path:
    return audio_export.render_audio_only(
        s, project, {"bed": src}, out, bitrate="192k", channels=0)


# --------------------------------------------------------------- op contract


def test_op_validates_and_applies() -> None:
    project = _project(_clip(Path("x.wav")))
    nxt, _touched = apply_ops(project, [SetAudioClean(
        clip_id="a1", engine="rnnoise", strength=0.7, highpass_hz=80)])
    assert nxt.track("A1").clips[0].audio_clean == {
        "engine": "rnnoise", "model": "voice", "strength": 0.7,
        "highpass_hz": 80.0}
    # input project is never mutated
    assert project.track("A1").clips[0].audio_clean == {}

    cleared, _ = apply_ops(nxt, [SetAudioClean(clip_id="a1", enabled=False)])
    assert cleared.track("A1").clips[0].audio_clean == {}


def test_op_rejects_non_audio_and_bad_ranges() -> None:
    video = Project(
        project_id="prj_clean",
        timebase=Timebase(fps_num=30, fps_den=1),
        canvas=Canvas(width=320, height=180),
        tracks=[Track(id="V1", type="video", clips=[
            Clip(id="v1", asset_id="img", track_id="V1",
                 duration_frames=30)])],
    )
    with pytest.raises(DomainError) as exc:
        apply_ops(video, [SetAudioClean(clip_id="v1")])
    assert exc.value.payload["code"] == "SCHEMA"

    project = _project(_clip(Path("x.wav")))
    for bad in ({"strength": 0.0}, {"strength": 1.5},
                {"highpass_hz": 900}):
        with pytest.raises(DomainError) as exc:
            apply_ops(project, [SetAudioClean(clip_id="a1", **bad)])
        assert exc.value.payload["code"] == "SCHEMA"
    # engine is a Literal: rejected at model validation time.
    with pytest.raises(Exception):
        SetAudioClean(clip_id="a1", engine="magic")


def test_bundled_model_is_present_and_matches_notice() -> None:
    from vidcraft.resources import packaged_model

    path = packaged_model("rnnoise/voice.rnnn")
    assert path is not None and path.is_file()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == \
        "f1357c4e5be9dee8467bead486dfced2d75b640c26ad0b594fa7f102322371d9"
    notice = packaged_model("rnnoise/NOTICE.md")
    assert notice is not None and notice.is_file()


def test_catalog_lists_the_op() -> None:
    from vidcraft.domain import op_catalog

    assert "set_audio_clean" in op_catalog.op_names()


# --------------------------------------------------------------- rendering


@needs_ffmpeg
def test_spectral_cleanup_runs_and_changes_signal(tmp_path: Path) -> None:
    # afftdn is a mild spectral smoother (no speech model): it must execute
    # deterministically and actually alter the samples, not be a no-op.
    s = _settings(tmp_path)
    src = _noise_wav(s, tmp_path / "noise.wav")
    dry = _render(s, _project(_clip(src)), src, tmp_path / "dry.m4a")
    cleaned = _render(s, _project(_clip(
        src, audio_clean={"engine": "spectral", "strength": 0.9,
                          "highpass_hz": 0.0})), src,
        tmp_path / "clean.m4a")

    def _pcm_digest(path: Path) -> str:
        proc = subprocess.run(
            [s.ffmpeg_bin, "-v", "error", "-i", str(path),
             "-f", "s16le", "-ac", "1", "-ar", "48000", "-"],
            capture_output=True, timeout=120, shell=False)
        assert proc.returncode == 0
        return hashlib.sha256(proc.stdout).hexdigest()

    assert dry.is_file() and cleaned.is_file()
    assert _pcm_digest(dry) != _pcm_digest(cleaned)


@needs_ffmpeg
def test_rnnoise_removes_noise_in_silence_and_keeps_tone(
        tmp_path: Path) -> None:
    s = _settings(tmp_path)
    if not be._has_audio_filter(s, "arnndn"):
        pytest.skip("ffmpeg build has no arnndn (RNNoise)")
    src = _noise_wav(s, tmp_path / "mixed.wav", mixed=True)
    dry = _render(s, _project(_clip(src)), src, tmp_path / "dry.m4a")
    cleaned = _render(s, _project(_clip(
        src, audio_clean={"engine": "rnnoise", "model": "voice",
                          "strength": 1.0})), src,
        tmp_path / "rnn.m4a")
    # 1.0-1.9 s is the noise-only gap: RNNoise must push it far down.
    gap_drop = (_mean_db(s, dry, start=1.0, dur=0.9)
                - _mean_db(s, cleaned, start=1.0, dur=0.9))
    assert gap_drop > 8.0, f"RNNoise left the noise gap at {gap_drop} dB"
    # Output is not a silent placeholder and keeps its duration.
    assert _mean_db(s, cleaned) > -60.0


@needs_ffmpeg
def test_mixed_strength_blends_dry_and_wet(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    if not be._has_audio_filter(s, "arnndn"):
        pytest.skip("ffmpeg build has no arnndn (RNNoise)")
    src = _noise_wav(s, tmp_path / "mixed.wav", mixed=True)
    full = _render(s, _project(_clip(
        src, audio_clean={"engine": "rnnoise", "strength": 1.0})), src,
        tmp_path / "full.m4a")
    half = _render(s, _project(_clip(
        src, audio_clean={"engine": "rnnoise", "strength": 0.5})), src,
        tmp_path / "half.m4a")
    dry = _render(s, _project(_clip(src)), src, tmp_path / "dry.m4a")
    # In the noise gap, half-wet sits between dry and fully cleaned.
    d_gap = _mean_db(s, dry, start=1.0, dur=0.9)
    h_gap = _mean_db(s, half, start=1.0, dur=0.9)
    f_gap = _mean_db(s, full, start=1.0, dur=0.9)
    assert f_gap < h_gap < d_gap - 1.0


@needs_ffmpeg
def test_rnnoise_without_filter_is_unsupported(tmp_path: Path,
                                               monkeypatch) -> None:
    s = _settings(tmp_path)
    src = _noise_wav(s, tmp_path / "noise.wav")
    monkeypatch.setattr(be, "_has_audio_filter", lambda *a, **k: False)
    with pytest.raises(DomainError) as exc:
        _render(s, _project(_clip(
            src, audio_clean={"engine": "rnnoise"})), src,
            tmp_path / "x.m4a")
    assert exc.value.payload["code"] == "UNSUPPORTED"
    assert "arnndn" in exc.value.payload["message"]


def test_unknown_model_is_schema_error() -> None:
    with pytest.raises(DomainError) as exc:
        be._audio_clean_model_path("nope")
    assert exc.value.payload["code"] == "SCHEMA"


def test_v2_lowering_blocks_audio_clean(tmp_path: Path) -> None:
    project = _project(_clip(Path("x.wav"),
                             audio_clean={"engine": "rnnoise"}))
    plan, diagnostics = _lowering.lower_project(project, asset_meta={})
    assert any(d["severity"] == "block" and "audio_clean" in d["message"]
               for d in diagnostics)
    node = next(n for n in plan.nodes if n.kind == "audio_decode")
    assert node.params["audio_clean"] == {"engine": "rnnoise"}

    src = _noise_wav(_settings(tmp_path), tmp_path / "n.wav")
    with pytest.raises(DomainError) as exc:
        plan_to_slice(plan, diagnostics, {"bed": src})
    assert exc.value.payload["location"]["feature"] == "audio-clean"

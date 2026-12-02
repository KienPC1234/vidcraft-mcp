"""Wave 2 clip-math regressions (Agent R1): rate-aware split/trim/slot/audio.

Pure rational checks (no ffmpeg, no network) proving the Wave-1 helpers are
actually wired into the edit path:

* ``split_at`` advances ``src_in`` by CONSUMED source frames (speed/curve +
  src/project rate ratio), not by the raw timeline offset.
* ``trim`` start/duration scale ``src_in``/``src_out`` the same way.
* Clips with no usable src rate keep the legacy 1:1 advance byte-identically.
* Video-slot source offset uses the stamped asset rate when the manifest
  carries one, else the legacy project-fps value exactly.
* ``render_audio_only`` accepts and forwards ``asset_meta`` (VFR guard
  coverage) with no behavior change when omitted.
"""
from __future__ import annotations

import inspect
from fractions import Fraction
from types import SimpleNamespace

import pytest

from vidcraft.domain.models import Clip, Project, Track
from vidcraft.render import audio_export
from vidcraft.render.codevideo_render import _slot_start_sec
from vidcraft.timeline.transaction import apply_ops


def _clip(**kw):
    base = dict(id="c1", asset_id="a1", track_id="V1",
                src_in=0, src_out=100,
                start_frame=0, duration_frames=60)
    base.update(kw)
    return Clip(**base)


def _project(clip: Clip, fps_num: int = 30, fps_den: int = 1) -> Project:
    proj = Project(project_id="p1",
                   tracks=[Track(id="V1", type="video", clips=[clip])])
    proj.timebase.fps_num = fps_num
    proj.timebase.fps_den = fps_den
    return proj


def _only_video_clips(proj: Project):
    return proj.track("V1").clips


# ------------------------------------------------------- split_at ---

def test_split_at_speed2_mixed_rates_consumes_not_offsets():
    """30 project frames @speed 2 on a 25 fps source consume 50 src frames.

    Root cause pinned: handlers called the legacy 3-arg ``split_clip`` so
    the right half started at ``src_in + 30`` (timeline offset) instead of
    ``src_in + 50`` (consumed source frames).
    """
    clip = _clip(src_in=0, src_out=120, src_rate_num=25, src_rate_den=1,
                 duration_frames=60, speed=2.0)
    nxt, _ = apply_ops(_project(clip), [
        {"op": "split_at", "clip_id": "c1", "at_frame": 30}])
    clips = sorted(_only_video_clips(nxt), key=lambda c: c.start_frame)
    assert len(clips) == 2
    left, right = clips
    assert (left.duration_frames, right.duration_frames) == (30, 30)
    assert right.src_in == 50  # not the legacy 30
    assert left.src_out == 50


def test_split_at_same_rate_speed1_matches_legacy():
    """Speed 1 with src rate == project rate is exactly the legacy 1:1."""
    clip = _clip(src_in=10, src_out=70, src_rate_num=30, src_rate_den=1,
                 duration_frames=60, speed=1.0)
    nxt, _ = apply_ops(_project(clip), [
        {"op": "split_at", "clip_id": "c1", "at_frame": 30}])
    clips = sorted(_only_video_clips(nxt), key=lambda c: c.start_frame)
    assert clips[1].src_in == 40
    assert clips[0].src_out == 40


def test_split_at_legacy_no_src_rate_stays_one_to_one():
    """Unstamped clips (no usable rate) keep byte-identical 1:1 behavior.

    Speed is deliberately 2.0: without a src rate the advance must still be
    the raw offset (40), proving the fallback ignores speed scaling exactly
    like before.
    """
    clip = _clip(src_in=10, src_out=70, src_rate_num=0, src_rate_den=0,
                 duration_frames=60, speed=2.0)
    nxt, _ = apply_ops(_project(clip), [
        {"op": "split_at", "clip_id": "c1", "at_frame": 30}])
    clips = sorted(_only_video_clips(nxt), key=lambda c: c.start_frame)
    assert (clips[1].src_in, clips[0].src_out) == (40, 40)


# ----------------------------------------------------------- trim ---

def test_trim_start_mixed_rate_scales_src_in():
    """Trimming 30 project frames off a 25 fps source advances src by 25.

    Root cause pinned: ``handle_trim`` did ``src_in += delta`` (1:1), so a
    30-frame trim on a 25 fps-src/30 fps-project timeline landed 5 source
    frames late.
    """
    clip = _clip(src_in=10, src_out=70, src_rate_num=25, src_rate_den=1,
                 start_frame=0, duration_frames=60, speed=1.0)
    nxt, _ = apply_ops(_project(clip), [
        {"op": "trim", "clip_id": "c1", "start_frame": 30}])
    (got,) = _only_video_clips(nxt)
    assert got.start_frame == 30
    assert got.duration_frames == 30
    assert got.src_in == 35  # 10 + floor(30 * 25/30), not the legacy 40


def test_trim_start_speed2_mixed_rates_consumes_double():
    """Speed 2 doubles the consumption: 30 project frames consume 50."""
    clip = _clip(src_in=0, src_out=120, src_rate_num=25, src_rate_den=1,
                 start_frame=0, duration_frames=60, speed=2.0)
    nxt, _ = apply_ops(_project(clip), [
        {"op": "trim", "clip_id": "c1", "start_frame": 30}])
    (got,) = _only_video_clips(nxt)
    assert got.src_in == 50
    assert got.duration_frames == 30


def test_trim_duration_mixed_rate_scales_src_out():
    """A 30-frame window on a 25 fps source spans 25 source frames."""
    clip = _clip(src_in=0, src_out=60, src_rate_num=25, src_rate_den=1,
                 start_frame=0, duration_frames=60, speed=1.0)
    nxt, _ = apply_ops(_project(clip), [
        {"op": "trim", "clip_id": "c1", "duration_frames": 30}])
    (got,) = _only_video_clips(nxt)
    assert got.duration_frames == 30
    assert got.src_out == 25  # not the legacy src_in + 30


def test_trim_legacy_no_src_rate_stays_one_to_one():
    """Unstamped trims keep the exact legacy ``+= delta`` / ``+= nd``."""
    clip = _clip(src_in=10, src_out=70, src_rate_num=0, src_rate_den=0,
                 start_frame=0, duration_frames=60, speed=2.0)
    nxt, _ = apply_ops(_project(clip), [
        {"op": "trim", "clip_id": "c1", "start_frame": 30}])
    (got,) = _only_video_clips(nxt)
    assert (got.src_in, got.duration_frames) == (40, 30)
    nxt2, _ = apply_ops(_project(
        _clip(src_in=10, src_out=70, src_rate_num=0, src_rate_den=0,
              start_frame=0, duration_frames=60, speed=2.0)), [
        {"op": "trim", "clip_id": "c1", "duration_frames": 20}])
    (got2,) = _only_video_clips(nxt2)
    assert got2.src_out == 30  # src_in + nd, unscaled


# ----------------------------------------------------- slot clock ---

def test_slot_start_sec_uses_stamped_rate():
    """25 stamped src frames @25 fps == exactly 1 source second."""
    assert _slot_start_sec(25, Fraction(30, 1),
                           {"fps_num": 25, "fps_den": 1}) == Fraction(1, 1)
    # NTSC stamping stays rational: 15000 @30000/1001 == 1001/2 s.
    assert _slot_start_sec(15000, Fraction(30, 1),
                           {"fps_num": 30000, "fps_den": 1001}
                           ) == Fraction(1001, 2)


def test_slot_start_sec_fallback_is_byte_identical():
    """Missing/invalid stamps keep the legacy ``src_in / project fps``."""
    assert _slot_start_sec(25, Fraction(30, 1), {}) == Fraction(25, 30)
    assert _slot_start_sec(25, Fraction(30, 1), None) == Fraction(25, 30)
    assert _slot_start_sec(7, Fraction(30, 1),
                           {"fps_num": 0, "fps_den": 0}) == Fraction(7, 30)
    assert _slot_start_sec(7, Fraction(30, 1),
                           {"fps_num": -25, "fps_den": 1}) == Fraction(7, 30)


# --------------------------------------------------- audio export ---

def test_audio_export_accepts_asset_meta_kwarg():
    """The kwarg exists, defaults to None, and is documented as VFR-guard."""
    sig = inspect.signature(audio_export.render_audio_only)
    assert "asset_meta" in sig.parameters
    assert sig.parameters["asset_meta"].default is None


def test_audio_export_forwards_asset_meta_to_bed(monkeypatch, tmp_path):
    """The manifest reaches ``_mix_audio_bed``; ``None`` without the kwarg.

    The bed is stubbed to capture kwargs and mix down to nothing, so the
    export raises the usual MEDIA envelope — proving the call path ran and
    forwarded the manifest without needing ffmpeg.
    """
    import vidcraft.render.compiler as _compiler
    import vidcraft.render.ffmpeg_backend as _be

    node = SimpleNamespace(params={})
    plan = SimpleNamespace(audio_nodes=[node])
    monkeypatch.setattr(_compiler, "compile_project", lambda *a, **k: plan)
    monkeypatch.setattr(audio_export, "usable_audio_nodes",
                        lambda *a, **k: [node])
    seen: dict = {}

    def _capture(*a, **k):
        seen.update(k)
        return None

    monkeypatch.setattr(_be, "_mix_audio_bed", _capture)

    proj = Project(project_id="p1", tracks=[
        Track(id="A1", type="audio", clips=[
            _clip(id="a1", track_id="A1", start_frame=0, duration_frames=30),
        ]),
    ])
    from vidcraft.settings import Settings

    meta = {"a1": {"kind": "audio", "vfr_suspect": True}}
    with pytest.raises(Exception) as ei:
        audio_export.render_audio_only(
            Settings(data_dir=tmp_path / "ws"), proj, {},
            tmp_path / "bed.m4a", asset_meta=meta)
    payload = getattr(ei.value, "payload", None) or {}
    assert payload.get("code") == "MEDIA" or "MEDIA" in str(ei.value)
    assert seen.get("asset_meta") == meta

    seen.clear()
    with pytest.raises(Exception):
        audio_export.render_audio_only(
            Settings(data_dir=tmp_path / "ws2"), proj, {},
            tmp_path / "bed2.m4a")
    assert seen.get("asset_meta") is None

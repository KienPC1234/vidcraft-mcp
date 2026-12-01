"""Golden tests: SourceTimeMap VFR / mixed-fps / speed (P1-01).

Pure rational checks — no ffmpeg, no network. Every expectation is an exact
frame identity or time value, never just a duration comparison.
"""
from fractions import Fraction

import pytest

from vidcraft.domain import timemap as tm
from vidcraft.domain.models import Clip, Project, Track
from vidcraft.media.probe import _rate_pair
from vidcraft.render import compiler


def _clip(**kw):
    base = dict(id="c1", asset_id="a1", track_id="V1",
                src_in=0, src_out=100, src_rate_num=30, src_rate_den=1,
                start_frame=0, duration_frames=100)
    base.update(kw)
    return Clip(**base)


# ------------------------------------------------ same-rate identity ---

@pytest.mark.parametrize("num,den", [
    (24, 1), (25, 1), (30, 1), (60, 1),
    (24000, 1001), (30000, 1001),
])
def test_constant_same_rate_identity(num, den):
    """Speed 1, src rate == project rate: output frame N reads src_in + N."""
    proj = Fraction(num, den)
    c = _clip(src_in=10, src_rate_num=num, src_rate_den=den, duration_frames=50)
    for rel in (0, 1, 24, 49):
        assert tm.source_position(c, rel, proj, Fraction(num, den)) == 10 + rel
        assert tm.source_index(c, rel, proj, Fraction(num, den)) == 10 + rel


def test_ntsc_drop_frame_rates_exact():
    """30000/1001 and 24000/1001 never accumulate binary-float error."""
    for num, den in ((30000, 1001), (24000, 1001)):
        proj = src = Fraction(num, den)
        c = _clip(src_in=0, src_rate_num=num, src_rate_den=den,
                  duration_frames=200000)
        # ~1h identity holds for sampled frames (float accumulation would not)
        for rel in (0, 1001, 17982, 107892, 199999):
            assert tm.source_index(c, rel, proj, src) == rel


def test_ntsc_hour_seek_exact_vs_float():
    """107892 source frames @30000/1001 = 26999973/7500 s (3599.9964 s).

    The naive float seek (``107892 / 29.97``) lands on exactly 3600.0 — off
    by 3.6 ms (~173 audio samples @48 kHz). Rational seek is exact.
    """
    exact = tm.src_seconds(107892, Fraction(30000, 1001))
    assert exact == Fraction(26999973, 7500)
    assert exact == Fraction("3599.9964")
    naive = 107892 / 29.97
    assert naive == 3600.0  # IEEE754 double rounds here: the bug, pinned
    assert abs(naive - float(exact)) > 0.001


def test_float_seek_drifts_audio_sync():
    """Naive float seek over 1 h lands 3.6 ms late = 173 samples @48 kHz.

    ``107892 / 29.97`` is exactly 3600.0 in doubles while the true source
    time is 3599.9964 s. The rational clock never drifts; the float one does.
    """
    exact_samples = int(float(Fraction(107892, 1) / Fraction(30000, 1001) * 48000))
    assert exact_samples == 172799827
    naive_samples = int(107892 / 29.97 * 48000)
    assert naive_samples == 172800000  # the bug, pinned: 173 samples late
    assert naive_samples - exact_samples == 173


# ------------------------------------------------------- mixed fps ---

def test_mixed_src25_project2997():
    """25 fps source on a 30000/1001 timeline, speed 1: 1 source second per
    project second. 30000 project frames (= 1001 s) consume 25025 frames."""
    proj, src = Fraction(30000, 1001), Fraction(25, 1)
    c = _clip(src_in=0, src_rate_num=25, src_rate_den=1, duration_frames=30000)
    consumed = tm.consumed_src_frames(30000, 1.0, proj, src)
    assert consumed == 25025
    # output frame 0 -> source 0; frame 30000 lands exactly on 25025
    assert tm.source_position(c, 0, proj, src) == 0
    assert tm.source_position(c, 30000, proj, src) == 25025


def test_mixed_src60_project24():
    """60 fps source on a 24 fps timeline: 24 output frames consume 60."""
    proj, src = Fraction(24, 1), Fraction(60, 1)
    c = _clip(src_in=100, src_rate_num=60, src_rate_den=1, duration_frames=24)
    assert tm.consumed_src_frames(24, 1.0, proj, src) == 60
    assert tm.source_index(c, 12, proj, src) == 130  # half second in
    assert tm.source_index(c, 24, proj, src) == 160


def test_mixed_timeline_monotonic_no_repeat_gap():
    """Every output frame over 1 s maps forward, gaps stay < 2 src frames
    (25 fps src on 30 fps project duplicates at most every 6th frame)."""
    proj, src = Fraction(30, 1), Fraction(25, 1)
    c = _clip(src_in=0, src_rate_num=25, src_rate_den=1, duration_frames=30)
    idx = [tm.source_index(c, r, proj, src) for r in range(30)]
    assert idx[0] == 0 and idx[-1] == 24  # floor(29*25/30) = 24
    assert all(b >= a for a, b in zip(idx, idx[1:]))
    assert max(b - a for a, b in zip(idx, idx[1:])) <= 1


# ------------------------------------------------------------- VFR ---

def test_vfr_irregular_pts_lookup():
    """Irregular phone-VFR PTS table: exact index <-> PTS both directions."""
    table = [0.0, 0.033, 0.067, 0.100, 0.150, 0.183, 0.217]  # jitter + gap
    assert tm.vfr_pts_at(table, 4) == Fraction("0.150")
    assert tm.vfr_index_at(table, 0.149) == 3
    assert tm.vfr_index_at(table, 0.150) == 4
    assert tm.vfr_index_at(table, 0.182) == 4  # inside the gap: holds frame 4
    assert tm.vfr_index_at(table, 10.0) == 6  # clamps at the end
    with pytest.raises(ValueError):
        tm.vfr_index_at([], 1.0)


def test_vfr_needs_explicit_table():
    """No average-rate guessing: empty table raises, never synthesizes."""
    with pytest.raises(ValueError):
        tm.vfr_pts_at([], 0)


# --------------------------------------- split / trim / slip / speed ---

def test_split_speed1_advances_src_in():
    proj = src = Fraction(30, 1)
    c = _clip(src_in=50, duration_frames=100)
    assert tm.split_right_src_in(c, 30, proj, src) == 80


def test_split_speed2_consumes_double():
    """Speed 2: the right half starts at src_in + 2 * offset."""
    proj = src = Fraction(30, 1)
    c = _clip(src_in=50, duration_frames=100, speed=2.0)
    assert tm.split_right_src_in(c, 30, proj, src) == 110


def test_split_mixed_rate_scales():
    """25 fps src on 30 fps project, speed 1: offset 30 -> +25 src frames."""
    proj, src = Fraction(30, 1), Fraction(25, 1)
    c = _clip(src_in=0, src_rate_num=25, src_rate_den=1, duration_frames=60)
    assert tm.split_right_src_in(c, 30, proj, src) == 25


def test_split_ramp_integrates():
    """Linear 1x->3x ramp over 10 frames consumes 20 (trapezoid mean 2)."""
    proj = src = Fraction(30, 1)
    curve = [{"frame": 0, "rate": 1.0}, {"frame": 10, "rate": 3.0}]
    c = _clip(src_in=0, duration_frames=10, speed_curve=curve,
              speed_interp="linear")
    assert tm.ramp_src_units(curve, "linear", 10) == 20
    assert tm.split_right_src_in(c, 10, proj, src) == 20
    hold = tm.ramp_src_units(curve, "hold", 10)
    assert hold == 10  # hold keeps the left rate


def test_slip_keeps_timeline_clamps_zero():
    c = _clip(src_in=50, start_frame=10, duration_frames=100)
    assert tm.slip_src_in(c, -20) == 30
    assert tm.slip_src_in(c, -1000) == 0  # never negative


def test_reverse_mirrors_window():
    """Speed 1 reverse: frame 0 shows the last source frame, last shows first."""
    proj = src = Fraction(30, 1)
    c = _clip(src_in=50, src_out=150, duration_frames=100, effects=[
        {"id": "time.reverse", "params": {}}])
    assert tm.source_index(c, 0, proj, src) == 149
    assert tm.source_index(c, 99, proj, src) == 50
    assert tm.source_index(c, 49, proj, src) == 100


def test_reverse_speed2_mirrors_scaled_window():
    proj = src = Fraction(30, 1)
    c = _clip(src_in=0, duration_frames=10, speed=2.0, effects=[
        {"id": "time.reverse", "params": {}}])
    assert tm.source_index(c, 0, proj, src) == 18  # window is 20 wide
    assert tm.source_index(c, 9, proj, src) == 0


def test_freeze_first_and_last():
    proj = src = Fraction(30, 1)
    first = _clip(src_in=50, duration_frames=100,
                  effects=[{"id": "time.freeze", "params": {}}])
    last = _clip(src_in=50, duration_frames=100, effects=[
        {"id": "time.freeze", "params": {"hold_frame": "last"}}])
    for rel in (0, 37, 99):
        assert tm.source_index(first, rel, proj, src) == 50
        assert tm.source_index(last, rel, proj, src) == 149
    assert tm.freeze_index(first, proj, src) == 50
    assert tm.freeze_index(last, proj, src) == 149


# ------------------------------------------------------- audio sync ---

def test_audio_sync_same_rate():
    """48 kHz bed, 30 fps both sides: output frame 30 -> sample 48000."""
    proj = src = Fraction(30, 1)
    c = _clip(src_in=0, duration_frames=60)
    assert tm.audio_sample_at(c, 30, proj, src, 48000) == 48000
    assert tm.audio_sample_at(c, 0, proj, src, 48000) == 0


def test_audio_sync_ntsc_exact():
    """NTSC video + 48 kHz: exact rational sample, no float rounding."""
    proj = src = Fraction(30000, 1001)
    c = _clip(src_in=0, src_rate_num=30000, src_rate_den=1001,
              duration_frames=17982)
    assert tm.audio_sample_at(c, 17982, proj, src, 48000) == 28799971
    # float path would give 28800000 (3.6 ms late); rational does not
    assert tm.audio_sample_at(c, 17982, proj, src, 48000) != 28800000


def test_audio_sync_follows_speed():
    proj = src = Fraction(30, 1)
    c = _clip(src_in=0, duration_frames=60, speed=2.0)
    assert tm.audio_sample_at(c, 30, proj, src, 48000) == 96000


# --------------------------------------- seek + fallback + compiler ---

def test_seek_valid_rate_exact_string():
    proj = Fraction(30000, 1001)
    c = _clip(src_in=15000, src_rate_num=30000, src_rate_den=1001)
    got = tm.seek_for_node(c, proj)
    assert got["src_rate_num"] == 30000 and got["src_rate_den"] == 1001
    assert got["src_seek_sec"] == "1001/2"  # 15015 * 1001/30000 = 1001/2
    assert Fraction(got["src_seek_sec"]) == Fraction(1001, 2)


def test_seek_missing_rate_falls_back():
    """Invalid src rate -> {} so the backend keeps legacy behaviour."""
    proj = Fraction(30, 1)
    assert tm.seek_for_node(_clip(src_rate_num=0, src_rate_den=0), proj) == {}
    assert tm.seek_for_node(_clip(src_rate_num=-1, src_rate_den=1), proj) == {}
    assert not tm.has_src_rate(_clip(src_rate_num=0, src_rate_den=0))


def test_legacy_fallback_identical_when_rates_match():
    """Same-rate clips: legacy and rational seeks agree exactly."""
    proj = src = Fraction(30, 1)
    for src_in in (0, 1, 29, 15015):
        assert tm.legacy_src_seconds(src_in, proj) == tm.src_seconds(src_in, src)


def test_legacy_differs_for_mixed_rates():
    """25 fps src_in on a 30 fps project: legacy (src_in/30) is wrong."""
    assert tm.legacy_src_seconds(25, Fraction(30, 1)) == Fraction(25, 30)
    assert tm.src_seconds(25, Fraction(25, 1)) == 1


def _project_with(clip: Clip) -> Project:
    return Project(project_id="p1",
                   tracks=[Track(id="V1", type="video", clips=[clip])])


def test_compiler_emits_rational_seek():
    c = _clip(id="v1", src_in=15000, src_rate_num=30000, src_rate_den=1001,
              duration_frames=30)
    p = _project_with(c)
    p.timebase.fps_num, p.timebase.fps_den = 30000, 1001
    plan = compiler.compile_project(p)
    node = next(n for n in plan.nodes if n.id == "v1")
    assert node.params["src_in"] == 15000  # legacy field untouched
    assert node.params["src_seek_sec"] == "1001/2"
    assert (node.params["src_rate_num"], node.params["src_rate_den"]) == (30000, 1001)


def test_compiler_fallback_omits_seek():
    c = _clip(id="v1", src_in=10, src_rate_num=0, src_rate_den=0,
              duration_frames=30)
    plan = compiler.compile_project(_project_with(c))
    node = next(n for n in plan.nodes if n.id == "v1")
    assert "src_seek_sec" not in node.params
    assert node.params["src_in"] == 10


# ------------------------------------------------------------- probe ---

def test_rate_pair_parsing():
    assert _rate_pair("30000/1001") == (30000, 1001)
    assert _rate_pair("25/1") == (25, 1)
    assert _rate_pair("0/0") == (0, 1)  # unknown, never guessed
    assert _rate_pair("") == (0, 1)
    assert _rate_pair("bogus") == (0, 1)
    assert _rate_pair(None) == (0, 1)

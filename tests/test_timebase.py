"""Tests for rational timebase (master §6)."""
from vidcraft.domain.timebase import RationalRate, parse_rate


def test_2997_roundtrip():
    r = parse_rate("30000/1001")
    assert r.seconds_to_frames(60.0) == 1798  # 59.94 * 60 ≈ 1798
    assert abs(r.frames_to_seconds(1798) - 60.0) < 0.05


def test_common_rates():
    assert RationalRate(30, 1).seconds_to_frames(1.5) == 45
    assert parse_rate("30").fps_float == 30.0

"""Rational timebase. Frames are integers. No float as source of truth (master §6)."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction


@dataclass(frozen=True)
class RationalRate:
    """Project timebase, e.g. 30000/1001 for 29.97fps."""

    num: int
    den: int = 1

    def __post_init__(self) -> None:
        if self.den <= 0 or self.num <= 0:
            raise ValueError("fps_num/den must be > 0")

    @property
    def fraction(self) -> Fraction:
        return Fraction(self.num, self.den)

    @property
    def fps_float(self) -> float:
        return float(self.fraction)

    def seconds_to_frames(self, seconds: float) -> int:
        """Round once at boundary. Single place where float->frames happens."""
        return int(round(seconds * self.fps_float))

    def frames_to_seconds(self, frames: int) -> float:
        return frames / self.fps_float


COMMON_RATES: dict[str, RationalRate] = {
    "24": RationalRate(24, 1),
    "25": RationalRate(25, 1),
    "30": RationalRate(30, 1),
    "29.97": RationalRate(30000, 1001),
    "23.976": RationalRate(24000, 1001),
    "60": RationalRate(60, 1),
}


def parse_rate(raw: str | dict | RationalRate) -> RationalRate:
    if isinstance(raw, RationalRate):
        return raw
    if isinstance(raw, dict):
        return RationalRate(int(raw["fps_num"]), int(raw.get("fps_den", 1)))
    s = str(raw).strip()
    if s in COMMON_RATES:
        return COMMON_RATES[s]
    if "/" in s:  # "30000/1001"
        n, d = s.split("/", 1)
        return RationalRate(int(n), int(d))
    return RationalRate(int(float(s)), 1)

"""Rational timebase. Frames are integers. No float as source of truth (master §6)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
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

# Decimal labels that name an NTSC-style rational, not the literal decimal.
# "59.94" is the broadcast label for 60000/1001 — the exact decimal 5994/100
# would drift against real 59.94 fps footage, so the label wins (same rule as
# timemap.parse_rate_text; AGENTS.md §0.3: round once at the boundary).
_NTSC_DECIMALS: dict[str, RationalRate] = {
    "23.976": RationalRate(24000, 1001),
    "29.97": RationalRate(30000, 1001),
    "47.952": RationalRate(48000, 1001),
    "59.94": RationalRate(60000, 1001),
    "119.88": RationalRate(120000, 1001),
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
    if s in _NTSC_DECIMALS:  # broadcast label -> exact rational, never truncated
        return _NTSC_DECIMALS[s]
    try:
        frac = Fraction(Decimal(s))  # exact: "25.5" -> 51/2, never int() truncation
    except (InvalidOperation, ValueError, ArithmeticError) as e:
        raise ValueError(f"unknown frame rate {raw!r}") from e
    if frac <= 0:
        raise ValueError(f"frame rate must be > 0, got {raw!r}")
    return RationalRate(frac.numerator, frac.denominator)

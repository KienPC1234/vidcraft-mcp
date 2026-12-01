"""Source time map: rational project frame -> source PTS/frame-index.

Master plan v3.3 section 6 / AGENTS.md rule 2: rational time only. Frames are
integers in a declared rate (``fps_num``/``fps_den``); float seconds are never
the source of truth. Every function here works in :class:`Fraction` and rounds
exactly once at the boundary (``floor`` to a frame/sample index).

What this maps
--------------
* ``src_in``/``src_out`` live in SOURCE frames at the clip's source rate
  (``Clip.src_rate_num/den``). Editorial placement (``start_frame``,
  ``duration_frames``) lives in PROJECT frames at the project timebase.
* Constant ``speed`` scales source consumption per output frame; a
  ``speed_curve`` ramp wins over ``speed`` (same precedence as the backend).
* ``time.freeze`` holds one decoded frame (first, or last with
  ``hold_frame=last``); ``time.reverse`` mirrors the decoded window.
  freeze/reverse never combine with ``speed_curve`` (rejected at patch time);
  precedence here is freeze > reverse > curve > speed so a stale field can
  never silently double-apply.
* VFR sources have no single rate: callers pass an explicit PTS table and use
  ``vfr_index_at`` / ``vfr_pts_at``. The map never invents timestamps.

Fallback rule (no big-bang): every helper that needs a source rate takes it
explicitly and returns ``None`` / omits keys when the rate is missing or
invalid (``<= 0``). The render path keeps its legacy behaviour
(``src_in / project_fps``) in that case — byte-identical to before.
"""
from __future__ import annotations

from bisect import bisect_right
from fractions import Fraction
from typing import Any, Mapping

__all__ = [
    "fraction_rate",
    "parse_rate_text",
    "clip_src_rate",
    "project_rate",
    "has_src_rate",
    "src_seconds",
    "legacy_src_seconds",
    "ramp_src_units",
    "consumed_src_frames",
    "source_position",
    "source_index",
    "freeze_index",
    "vfr_pts_at",
    "vfr_index_at",
    "audio_sample_at",
    "split_right_src_in",
    "slip_src_in",
    "seek_for_node",
]

# NTSC-style decimal labels accepted wherever a rate text is parsed.
_NTSC = {
    "23.976": (24000, 1001),
    "29.97": (30000, 1001),
    "47.952": (48000, 1001),
    "59.94": (60000, 1001),
    "119.88": (120000, 1001),
}


def fraction_rate(num: Any, den: Any = 1) -> Fraction:
    """``(num, den)`` -> exact :class:`Fraction`. Raises on ``<= 0``."""
    n, d = int(num), int(den)
    if n <= 0 or d <= 0:
        raise ValueError(f"rate must be > 0, got {num}/{den}")
    return Fraction(n, d)


def parse_rate_text(raw: Any) -> Fraction | None:
    """``'30000/1001'`` | ``'29.97'`` | ``'30'`` -> Fraction; ``None`` when
    unparseable (``'0/0'``, empty, garbage). Never guesses, never raises."""
    if raw is None:
        return None
    s = str(raw).strip().lower()
    if not s:
        return None
    if s in _NTSC:
        n, d = _NTSC[s]
        return Fraction(n, d)
    if "/" in s:
        a, b = s.split("/", 1)
        try:
            n, d = int(a.strip()), int(b.strip())
        except ValueError:
            return None
        if n <= 0 or d <= 0:
            return None
        return Fraction(n, d)
    try:
        return Fraction(str(float(s))).limit_denominator(1001 * 8)
    except ValueError:
        return None


def _num_den(obj: Any, num_key: str, den_key: str) -> tuple[Any, Any]:
    if isinstance(obj, Mapping):
        return obj.get(num_key), obj.get(den_key)
    return getattr(obj, num_key, None), getattr(obj, den_key, None)


def has_src_rate(clip: Any) -> bool:
    """True when the clip carries a usable positive source rate."""
    try:
        n, d = _num_den(clip, "src_rate_num", "src_rate_den")
        return int(n) > 0 and int(d) > 0
    except (TypeError, ValueError):
        return False


def clip_src_rate(clip: Any) -> Fraction | None:
    """Clip source rate, or ``None`` when missing/invalid (legacy fallback)."""
    try:
        n, d = _num_den(clip, "src_rate_num", "src_rate_den")
        return fraction_rate(n, d)
    except (TypeError, ValueError):
        return None


def project_rate(proj_or_timebase: Any) -> Fraction:
    """Project timebase rate. Raises on invalid input (a project always has
    a timebase; there is no legacy fallback here)."""
    tb = getattr(proj_or_timebase, "timebase", proj_or_timebase)
    n, d = _num_den(tb, "fps_num", "fps_den")
    return fraction_rate(n if n is not None else 30, d if d is not None else 1)


def src_seconds(src_in: int, src_rate: Fraction) -> Fraction:
    """Source-frame offset -> exact source seconds (rational seek ``ss``)."""
    return Fraction(int(src_in), 1) / src_rate


def legacy_src_seconds(src_in: int, proj_rate: Fraction) -> Fraction:
    """Pre-timemap behaviour: ``src_in`` divided by the PROJECT rate.

    Kept so callers (and tests) can prove the fallback path is byte-identical
    to the old renderer when no source rate is known.
    """
    return Fraction(int(src_in), 1) / proj_rate


def _rate_of(value: Any) -> Fraction:
    """Keyframe/constant rate -> Fraction. One parse at the boundary: floats
    go through ``str()`` so 2.5 stays exactly 5/2 (never binary-float)."""
    return Fraction(str(float(value)))


def ramp_src_units(curve: list[dict], interp: str, out_frames: int) -> Fraction:
    """Source frames consumed by a ramp, in speed-1 OUTPUT-frame units.

    Exact integral of the piecewise rate over ``[0, out_frames)``: trapezoid
    per interval for ``linear`` (matches ``motion.ramp_pieces`` mean-rate
    semantics), left value for ``hold``. Bounds at 0, each interior keyframe,
    and ``out_frames``; edges hold. Returns a Fraction — the caller scales by
    ``src_rate / proj_rate`` (see :func:`consumed_src_frames`).
    """
    dur = int(out_frames)
    if dur <= 0 or not curve:
        return Fraction(0, 1)
    keys = sorted(curve, key=lambda k: float(k["frame"]))
    bounds: list[Fraction] = [Fraction(0, 1)]
    for k in keys:
        f = Fraction(str(float(k["frame"])))
        f = max(Fraction(0, 1), min(Fraction(dur, 1), f))
        if f > bounds[-1]:
            bounds.append(f)
    if bounds[-1] < dur:
        bounds.append(Fraction(dur, 1))

    def _at(f: Fraction) -> Fraction:
        if f <= Fraction(str(float(keys[0]["frame"]))):
            return _rate_of(keys[0]["rate"])
        if f >= Fraction(str(float(keys[-1]["frame"]))):
            return _rate_of(keys[-1]["rate"])
        for a, b in zip(keys, keys[1:]):
            fa, fb = Fraction(str(float(a["frame"]))), Fraction(str(float(b["frame"])))
            if fa <= f <= fb:
                if (interp or "linear") == "hold" or fb == fa:
                    return _rate_of(a["rate"])
                u = (f - fa) / (fb - fa)
                return _rate_of(a["rate"]) + (_rate_of(b["rate"]) - _rate_of(a["rate"])) * u
        return _rate_of(keys[-1]["rate"])

    total = Fraction(0, 1)
    for b0, b1 in zip(bounds, bounds[1:]):
        if b1 <= b0:
            continue
        r0, r1 = _at(b0), _at(b1)
        mean = r0 if (interp or "linear") == "hold" else (r0 + r1) / 2
        total += (b1 - b0) * mean
    return total


def consumed_src_frames(out_frames: int, speed: float,
                        proj_rate: Fraction, src_rate: Fraction,
                        curve: list[dict] | None = None,
                        interp: str = "linear") -> Fraction:
    """Source frames consumed by ``out_frames`` project frames.

    ``speed=1`` means natural rate: one project second consumes one source
    second (``src_rate`` frames), whatever the two rates are. A ramp wins
    over constant speed.
    """
    dur = int(out_frames)
    if dur <= 0:
        return Fraction(0, 1)
    if curve:
        units = ramp_src_units(curve, interp or "linear", dur)
    else:
        units = Fraction(dur, 1) * _rate_of(speed if speed else 1.0)
    return units * src_rate / proj_rate


def _effect_ids(effects: Any) -> set[str]:
    ids: set[str] = set()
    for e in effects or []:
        if isinstance(e, Mapping):
            ids.add(str(e.get("id", "")))
        else:
            ids.add(str(getattr(e, "id", "")))
    return ids


def _hold_frame(effects: Any) -> str:
    for e in effects or []:
        params = e.get("params", {}) if isinstance(e, Mapping) else getattr(e, "params", {})
        eid = e.get("id", "") if isinstance(e, Mapping) else getattr(e, "id", "")
        if eid == "time.freeze":
            hold = str((params or {}).get("hold_frame", "first"))
            if hold not in ("first", "last"):
                return "first"
            return hold
    return "first"


def source_position(clip: Any, rel_frame: int,
                    proj_rate: Fraction, src_rate: Fraction) -> Fraction:
    """Exact source-frame position for clip-local output frame ``rel_frame``.

    Precedence: freeze > reverse > curve > speed. Returns a Fraction; use
    :func:`source_index` for the single floor-to-index rounding.
    """
    rel = max(0, int(rel_frame))
    effects = getattr(clip, "effects", None) if not isinstance(clip, Mapping) else clip.get("effects")
    eids = _effect_ids(effects)
    src_in = int(getattr(clip, "src_in", None)
                 if not isinstance(clip, Mapping) else clip.get("src_in", 0) or 0)
    if "time.freeze" in eids:
        if _hold_frame(effects) == "last":
            dur = int(getattr(clip, "duration_frames", None)
                      if not isinstance(clip, Mapping) else clip.get("duration_frames", 0) or 0)
            total = consumed_src_frames(
                dur, _speed_of(clip), proj_rate, src_rate,
                _curve_of(clip), _interp_of(clip))
            return Fraction(src_in, 1) + total - Fraction(1, 1)
        return Fraction(src_in, 1)
    if "time.reverse" in eids:
        dur = int(getattr(clip, "duration_frames", None)
                  if not isinstance(clip, Mapping) else clip.get("duration_frames", 0) or 0)
        total = consumed_src_frames(
            dur, _speed_of(clip), proj_rate, src_rate,
            _curve_of(clip), _interp_of(clip))
        step_total = consumed_src_frames(
            rel + 1, _speed_of(clip), proj_rate, src_rate,
            _curve_of(clip), _interp_of(clip))
        return Fraction(src_in, 1) + total - step_total
    consumed = consumed_src_frames(
        rel, _speed_of(clip), proj_rate, src_rate,
        _curve_of(clip), _interp_of(clip))
    return Fraction(src_in, 1) + consumed


def _speed_of(clip: Any) -> float:
    v = getattr(clip, "speed", None) if not isinstance(clip, Mapping) else clip.get("speed", 1.0)
    try:
        return float(v) if v else 1.0
    except (TypeError, ValueError):
        return 1.0


def _curve_of(clip: Any) -> list[dict]:
    v = getattr(clip, "speed_curve", None) if not isinstance(clip, Mapping) else clip.get("speed_curve")
    return list(v or [])


def _interp_of(clip: Any) -> str:
    v = getattr(clip, "speed_interp", None) if not isinstance(clip, Mapping) else clip.get("speed_interp")
    return str(v or "linear")


def source_index(clip: Any, rel_frame: int,
                 proj_rate: Fraction, src_rate: Fraction) -> int:
    """Frame identity: ``floor`` of :func:`source_position` — the single
    rounding at the boundary. Clamped at ``src_in`` (never negative)."""
    src_in = int(getattr(clip, "src_in", None)
                 if not isinstance(clip, Mapping) else clip.get("src_in", 0) or 0)
    pos = source_position(clip, rel_frame, proj_rate, src_rate)
    idx = int(pos // 1)  # floor for positive values
    return max(src_in, idx)


def freeze_index(clip: Any, proj_rate: Fraction, src_rate: Fraction) -> int:
    """Held frame for a ``time.freeze`` clip (first or last of its window)."""
    src_in = int(getattr(clip, "src_in", None)
                 if not isinstance(clip, Mapping) else clip.get("src_in", 0) or 0)
    effects = getattr(clip, "effects", None) if not isinstance(clip, Mapping) else clip.get("effects")
    if _hold_frame(effects) == "last":
        dur = int(getattr(clip, "duration_frames", None)
                  if not isinstance(clip, Mapping) else clip.get("duration_frames", 0) or 0)
        total = consumed_src_frames(
            dur, _speed_of(clip), proj_rate, src_rate,
            _curve_of(clip), _interp_of(clip))
        return max(src_in, int((Fraction(src_in, 1) + total) // 1) - 1)
    return src_in


def _pts_frac(v: Any) -> Fraction:
    return Fraction(str(float(v)))


def vfr_pts_at(pts_table: list[Any], index: int) -> Fraction:
    """PTS (seconds) of source frame ``index`` from an explicit table."""
    if not pts_table:
        raise ValueError("empty PTS table (VFR needs an explicit table; never guessed)")
    i = max(0, min(int(index), len(pts_table) - 1))
    return _pts_frac(pts_table[i])


def vfr_index_at(pts_table: list[Any], t_sec: Any) -> int:
    """Newest frame with ``PTS <= t`` (bisect on exact Fractions)."""
    if not pts_table:
        raise ValueError("empty PTS table (VFR needs an explicit table; never guessed)")
    t = Fraction(str(float(t_sec)))
    fracs = [_pts_frac(v) for v in pts_table]
    return max(0, bisect_right(fracs, t) - 1)


def audio_sample_at(clip: Any, rel_frame: int,
                    proj_rate: Fraction, src_rate: Fraction,
                    sample_rate: int = 48000) -> int:
    """Source audio sample index for a clip-local output frame.

    Video and audio share one clock: the source position maps to source
    seconds (``/ src_rate``), then to samples (``* sample_rate``, floored).
    """
    if int(sample_rate) <= 0:
        raise ValueError("sample_rate must be > 0")
    pos = source_position(clip, rel_frame, proj_rate, src_rate)
    return int((pos / src_rate * int(sample_rate)) // 1)


def split_right_src_in(clip: Any, offset_out_frames: int,
                       proj_rate: Fraction, src_rate: Fraction) -> int:
    """Rate-aware ``src_in`` for the right half of a split at ``offset``.

    The legacy transaction advances ``src_in`` 1:1 with the timeline offset;
    the correct value advances by what the left half CONSUMED (scaled by
    speed/curve and the src/project rate ratio). Floored once, like frame
    identity. Trim/slip need no helper beyond this: trim-left is a split that
    drops the left half, slip is ``src_in + delta`` clamped ``>= 0``.
    """
    src_in = int(getattr(clip, "src_in", None)
                 if not isinstance(clip, Mapping) else clip.get("src_in", 0) or 0)
    consumed = consumed_src_frames(
        max(0, int(offset_out_frames)), _speed_of(clip), proj_rate, src_rate,
        _curve_of(clip), _interp_of(clip))
    return src_in + int(consumed // 1)


def slip_src_in(clip: Any, delta_src_frames: int) -> int:
    """Slip the source window by ``delta`` source frames; clamped ``>= 0``.

    Timeline placement and duration are untouched (pure slip semantics).
    """
    src_in = int(getattr(clip, "src_in", None)
                 if not isinstance(clip, Mapping) else clip.get("src_in", 0) or 0)
    return max(0, src_in + int(delta_src_frames))


def seek_for_node(clip: Any, proj_rate: Fraction) -> dict:
    """Rational seek metadata for one compiled video/overlay node.

    Returns ``{}`` when the clip has no usable source rate — the backend
    keeps its legacy ``src_in / project_fps`` seek (fallback, byte-identical).
    Otherwise returns ``src_rate_num/den`` plus ``src_seek_sec`` as an exact
    ``'num/den'`` string (never a float).
    """
    src_rate = clip_src_rate(clip)
    if src_rate is None:
        return {}
    src_in = int(getattr(clip, "src_in", None)
                 if not isinstance(clip, Mapping) else clip.get("src_in", 0) or 0)
    sec = src_seconds(src_in, src_rate)
    n, d = _num_den(clip, "src_rate_num", "src_rate_den")
    return {
        "src_rate_num": int(n),
        "src_rate_den": int(d),
        "src_seek_sec": f"{sec.numerator}/{sec.denominator}",
    }

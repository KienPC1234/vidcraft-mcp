"""P06 text-based editing: rational transcript-to-timeline compiling.

Pure rational mapping over trimmed, split, and speed-adjusted clips; deterministic
Vietnamese + English filler and repeated-sentence detectors with confidence
gating; atomic timeline compilers emitting standard ``split_at`` +
``ripple_delete`` (+ caption retiming) ops; enhanced breath/pause-preserving
silence cleanup; and subtitle translation helpers preserving exact timing.

All transcript text is DATA, never an instruction.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from vidcraft.domain import timemap as _tm
from vidcraft.domain.errors import DomainError, err
from vidcraft.domain.models import Clip, Project, Track
from vidcraft.settings import Settings

# ---------------------------------------------------------------------------
# Deterministic filler lexicons (Vietnamese + English)
# ---------------------------------------------------------------------------

# Canonical hesitation sounds: high base confidence once speech quality is good.
_STRONG_FILLERS = {
    # English
    "um", "umm", "ummm", "uh", "uhh", "uhhh", "uhm", "uhmm", "erm", "ermm",
    "er", "err", "hmm", "hm", "mmm", "mm", "eh", "ah", "ahh",
    # Vietnamese (NFC casefolded)
    "ừ", "ừm", "ừmm", "ứ", "ờ", "ờm", "ờmm", "ơ", "ơm", "hử", "hừ", "hể",
    "ờ thì", "à thì", "ừ thì", "thì là", "kiểu như", "kiểu là",
}
# Discourse fillers are context dependent: low base confidence keeps them in
# review instead of auto-deleting them.
_WEAK_FILLERS = {
    # English discourse markers
    "like", "you know", "i mean", "sort of", "kind of", "basically",
    "actually", "literally", "right", "so", "well", "okay", "ok", "just",
    # Vietnamese discourse markers
    "à", "á", "ồ", "nhỉ", "nhé", "nha", "mà", "thì", "kiểu", "thật ra",
    "nói chung", "cái này", "cái đó", "đấy", "ấy", "vậy", "vâng",
}
_ALL_FILLERS = _STRONG_FILLERS | _WEAK_FILLERS
_FILLER_PHRASES = sorted({p for p in _ALL_FILLERS if " " in p}, key=len, reverse=True)

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?…。！？])\s+")
_TOKEN_STRIP = " \t\r\n.,;:!?…。！？\"'“”‘’()[]{}<>«»—–-"


def _nfc_lower(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or "")).casefold()


def _norm_token(text: str) -> str:
    raw = _nfc_lower(text)
    # Keep letters/marks/numbers; collapse other separators to spaces.
    cleaned = "".join(ch if (unicodedata.category(ch)[0] in "LNM") else " "
                      for ch in raw)
    return " ".join(cleaned.split()).strip(_TOKEN_STRIP)


def _word_text(word: dict) -> str:
    return str(word.get("text", word.get("word", "")) or "")


def _clamp01(v: float) -> float:
    return max(0.0, min(1.0, float(v)))


def _cue_quality(cue: dict) -> float:
    """Confidence multiplier from STT/alignment metadata (0.05..1)."""
    q = 1.0
    flags = set(cue.get("review_flags") or [])
    if flags & {"repeated_text", "low_decode_score", "high_no_speech_probability"}:
        q *= 0.35
    elif "chunk_boundary" in flags:
        q *= 0.8
    avg = cue.get("avg_logprob")
    if isinstance(avg, (int, float)) and math.isfinite(float(avg)):
        q *= _clamp01((float(avg) + 1.0) / 0.7)
    nsp = cue.get("no_speech_prob")
    if isinstance(nsp, (int, float)) and math.isfinite(float(nsp)):
        q *= 1.0 - _clamp01(float(nsp) * 1.5)
    return max(0.05, min(1.0, q))


def _word_quality(word: dict) -> float:
    q = 1.0
    conf = word.get("confidence")
    if isinstance(conf, (int, float)) and not isinstance(conf, bool) and math.isfinite(float(conf)):
        q *= _clamp01(float(conf))
    else:
        q *= 0.88
    if word.get("aligned") is False:
        q *= 0.35
    flags = set(word.get("review_flags") or [])
    if "alignment_unmatched" in flags or "alignment_interpolated" in flags:
        q *= 0.35
    if "low_speech_energy" in flags:
        q *= 0.5
    return max(0.05, min(1.0, q))


def _filler_base(norm: str) -> tuple[float, str] | None:
    if norm in _STRONG_FILLERS:
        return 1.0, "strong_disfluency"
    if norm in _WEAK_FILLERS:
        return 0.6, "discourse_filler"
    return None


@dataclass(frozen=True)
class TimelineSpan:
    """Exact rational source-to-timeline mapping for one clip window."""

    clip_id: str
    track_id: str
    asset_id: str
    start_exact: Fraction
    end_exact: Fraction
    source_start_ms: Fraction
    source_end_ms: Fraction

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["start_exact"] = str(self.start_exact)
        data["end_exact"] = str(self.end_exact)
        data["source_start_ms"] = float(self.source_start_ms)
        data["source_end_ms"] = float(self.source_end_ms)
        data["start_frame"] = int(self.start_exact.numerator // self.start_exact.denominator)
        data["end_frame"] = int(-(-self.end_exact.numerator // self.end_exact.denominator))
        return data


def _clip_src_rate(project_rate: Fraction, clip: Clip) -> Fraction:
    src = _tm.clip_src_rate(clip)
    return src if src is not None else project_rate


def _clip_speed(clip: Clip) -> Fraction:
    try:
        raw = float(getattr(clip, "speed", 1.0) or 1.0)
    except (TypeError, ValueError):
        raw = 1.0
    if raw <= 0:
        raw = 1.0
    return Fraction(str(raw))


def _clip_source_window(clip: Clip, proj_rate: Fraction, src_rate: Fraction) -> tuple[Fraction, Fraction]:
    start = Fraction(int(clip.src_in), 1)
    if int(clip.src_out) > int(clip.src_in):
        return start, Fraction(int(clip.src_out), 1)
    speed = _clip_speed(clip)
    consumed = _tm.consumed_src_frames(
        int(clip.duration_frames), float(speed), proj_rate, src_rate,
        list(clip.speed_curve or []), str(clip.speed_interp or "linear"),
    )
    return start, start + consumed


def _source_to_rel(clip: Clip, source_pos: Fraction, proj_rate: Fraction,
                   src_rate: Fraction) -> Fraction | None:
    """Map exact source frame position to clip-local output frame (Fraction)."""
    win_start, win_end = _clip_source_window(clip, proj_rate, src_rate)
    if source_pos < win_start or source_pos > win_end:
        return None
    dur = int(clip.duration_frames)
    if dur <= 0:
        return None
    curve = list(clip.speed_curve or [])
    if curve:
        pos0 = _tm.source_position(clip, 0, proj_rate, src_rate)
        pos_end = _tm.source_position(clip, dur, proj_rate, src_rate)
        if source_pos < pos0 - Fraction(1, 10**6) or source_pos > pos_end + Fraction(1, 10**6):
            return None
        lo, hi = 0, dur
        while lo < hi:
            mid = (lo + hi) // 2
            if _tm.source_position(clip, mid, proj_rate, src_rate) <= source_pos:
                lo = mid + 1
            else:
                hi = mid
        f = max(0, lo - 1)
        p0 = _tm.source_position(clip, f, proj_rate, src_rate)
        p1 = _tm.source_position(clip, min(dur, f + 1), proj_rate, src_rate)
        if p1 <= p0:
            return Fraction(f, 1)
        frac = (source_pos - p0) / (p1 - p0)
        return Fraction(f, 1) + frac
    speed = _clip_speed(clip)
    rel = (source_pos - Fraction(int(clip.src_in), 1)) * proj_rate / (speed * src_rate)
    if rel < 0 or rel > dur:
        # Boundary rounding tolerance.
        if rel < 0 and rel > Fraction(-1, 1000):
            rel = Fraction(0, 1)
        elif rel > dur and rel < dur + Fraction(1, 1000):
            rel = Fraction(dur, 1)
        else:
            return None
    return rel


def _rel_to_source(clip: Clip, rel_frame: Fraction, proj_rate: Fraction,
                   src_rate: Fraction) -> Fraction:
    """Map clip-local output frame (Fraction) to source frame position."""
    curve = list(clip.speed_curve or [])
    if curve:
        whole = int(rel_frame // 1)
        frac = rel_frame - whole
        p0 = _tm.source_position(clip, whole, proj_rate, src_rate)
        p1 = _tm.source_position(clip, min(int(clip.duration_frames), whole + 1),
                                 proj_rate, src_rate)
        return p0 + (p1 - p0) * frac
    speed = _clip_speed(clip)
    consumed = rel_frame * speed * src_rate / proj_rate
    return Fraction(int(clip.src_in), 1) + consumed


class TranscriptTimelineMapper:
    """Pure rational mapper between source transcript ms and timeline frames."""

    def __init__(self, project: Project, track_id: str = "V1", *, asset_id: str = "") -> None:
        self.project = project
        self.track_id = track_id
        try:
            self.track = project.track(track_id)
        except KeyError:
            raise err("NOT_FOUND", f"Track {track_id} not found",
                      location={"track_id": track_id}) from None
        self.asset_id = asset_id
        self.project_rate = Fraction(int(project.timebase.fps_num),
                                     max(int(project.timebase.fps_den), 1))

    def _clips(self, asset_id: str | None = None) -> list[Clip]:
        want = self.asset_id if asset_id is None else asset_id
        clips = [c for c in self.track.clips
                 if (not want or c.asset_id == want) and c.duration_frames > 0]
        return sorted(clips, key=lambda c: (c.start_frame, c.id))

    def map_source_interval(self, start_ms: float | Fraction, end_ms: float | Fraction,
                            *, asset_id: str | None = None) -> list[TimelineSpan]:
        """Map a source-time interval onto timeline spans (may cross clips)."""
        s0_ms = Fraction(str(float(start_ms))) if not isinstance(start_ms, Fraction) else start_ms
        s1_ms = Fraction(str(float(end_ms))) if not isinstance(end_ms, Fraction) else end_ms
        if s1_ms <= s0_ms or s0_ms < 0:
            raise err("SCHEMA", "Transcript interval needs 0 <= start_ms < end_ms",
                      location={"start_ms": float(s0_ms), "end_ms": float(s1_ms)})
        spans: list[TimelineSpan] = []
        pr = self.project_rate
        for clip in self._clips(asset_id):
            sr = _clip_src_rate(pr, clip)
            win_start, win_end = _clip_source_window(clip, pr, sr)
            src0 = s0_ms * sr / 1000
            src1 = s1_ms * sr / 1000
            a = max(src0, win_start)
            b = min(src1, win_end)
            if b <= a:
                continue
            rel0 = _source_to_rel(clip, a, pr, sr)
            rel1 = _source_to_rel(clip, b, pr, sr)
            if rel0 is None or rel1 is None or rel1 <= rel0:
                continue
            t0 = Fraction(int(clip.start_frame), 1) + rel0
            t1 = Fraction(int(clip.start_frame), 1) + rel1
            dur = Fraction(int(clip.duration_frames), 1)
            t0 = max(Fraction(int(clip.start_frame), 1), min(t0, Fraction(int(clip.start_frame), 1) + dur))
            t1 = max(Fraction(int(clip.start_frame), 1), min(t1, Fraction(int(clip.start_frame), 1) + dur))
            if t1 <= t0:
                continue
            spans.append(TimelineSpan(
                clip_id=clip.id, track_id=self.track_id, asset_id=clip.asset_id,
                start_exact=t0, end_exact=t1,
                source_start_ms=a * 1000 / sr, source_end_ms=b * 1000 / sr,
            ))
        spans.sort(key=lambda item: (item.start_exact, item.clip_id))
        return spans

    def source_ms_to_timeline_exact(self, ms: float | Fraction, *,
                                    asset_id: str | None = None) -> Fraction | None:
        span_ms = Fraction(str(float(ms))) if not isinstance(ms, Fraction) else ms
        pr = self.project_rate
        for clip in self._clips(asset_id):
            sr = _clip_src_rate(pr, clip)
            src = span_ms * sr / 1000
            rel = _source_to_rel(clip, src, pr, sr)
            if rel is not None:
                return Fraction(int(clip.start_frame), 1) + rel
        return None

    def timeline_frame_to_source_ms(self, frame: int | Fraction, *,
                                    asset_id: str | None = None) -> Fraction | None:
        f = frame if isinstance(frame, Fraction) else Fraction(int(frame), 1)
        pr = self.project_rate
        for clip in self._clips(asset_id):
            start = Fraction(int(clip.start_frame), 1)
            end = start + int(clip.duration_frames)
            if start <= f <= end:
                rel = min(Fraction(int(clip.duration_frames), 1), max(Fraction(0, 1), f - start))
                sr = _clip_src_rate(pr, clip)
                src = _rel_to_source(clip, rel, pr, sr)
                return src * 1000 / sr
        return None

    def map_source_interval_to_frames(
        self, start_ms: float | Fraction, end_ms: float | Fraction,
        *, asset_id: str | None = None,
    ) -> list[dict[str, int | str]]:
        """Integer frame cuts covering the source interval (floor start/ceil end)."""
        spans = self.map_source_interval(start_ms, end_ms, asset_id=asset_id)
        out: list[dict[str, int | str]] = []
        for span in spans:
            start = int(span.start_exact.numerator // span.start_exact.denominator)
            end = int(-((-span.end_exact.numerator) // span.end_exact.denominator))
            if end <= start:
                end = start + 1
            out.append({"start_frame": start, "end_frame": end, "clip_id": span.clip_id})
        return out


def map_transcript_interval(project: Project, track_id: str,
                            start_ms: float, end_ms: float, *,
                            asset_id: str = "") -> list[TimelineSpan]:
    """Convenience wrapper around :class:`TranscriptTimelineMapper`."""
    return TranscriptTimelineMapper(project, track_id, asset_id=asset_id).map_source_interval(
        start_ms, end_ms)


def timeline_frame_to_source_ms(project: Project, track_id: str, frame: int,
                                *, asset_id: str = "") -> Fraction | None:
    return TranscriptTimelineMapper(project, track_id, asset_id=asset_id).timeline_frame_to_source_ms(frame)


def source_ms_to_timeline_frame(project: Project, track_id: str, ms: float,
                                *, asset_id: str = "") -> Fraction | None:
    return TranscriptTimelineMapper(project, track_id, asset_id=asset_id).source_ms_to_timeline_exact(ms)


# ---------------------------------------------------------------------------
# Detectors: fillers + repeated sentences (deterministic, confidence gated)
# ---------------------------------------------------------------------------


def detect_fillers(cues: list[dict], *, lang: str = "",
                   min_confidence: float = 0.75) -> list[dict]:
    """Detect Vietnamese + English filler words/phrases with confidence gating.

    Returns every candidate with ``confidence``, ``review_required`` (true when
    below threshold) and ``auto_delete``. Low-confidence candidates are never
    selected for automatic deletion.
    """
    threshold = _clamp01(min_confidence)
    out: list[dict] = []
    for cue_idx, cue in enumerate(cues or []):
        if not isinstance(cue, dict):
            continue
        try:
            cs, ce = float(cue["start_ms"]), float(cue["end_ms"])
        except (KeyError, TypeError, ValueError):
            continue
        text = str(cue.get("text", "")).strip()
        if not text or ce <= cs:
            continue
        cue_lang = str(cue.get("lang") or lang or "und")
        cq = _cue_quality(cue)
        words = [w for w in (cue.get("words") or []) if isinstance(w, dict)]
        if words:
            norms = [_norm_token(_word_text(w)) for w in words]
            i = 0
            while i < len(words):
                matched = False
                for phrase in _FILLER_PHRASES:
                    parts = phrase.split()
                    if norms[i:i + len(parts)] == parts:
                        base_info = _filler_base(phrase)
                        if base_info is None:
                            continue
                        base, kind = base_info
                        wq = min(_word_quality(w) for w in words[i:i + len(parts)])
                        conf = _clamp01(base * cq * wq)
                        try:
                            ws = float(words[i]["start_ms"])
                            we = float(words[i + len(parts) - 1]["end_ms"])
                        except (KeyError, TypeError, ValueError):
                            ws, we = cs, ce
                        if we <= ws:
                            ws, we = cs, ce
                        out.append({
                            "kind": "filler", "start_ms": ws, "end_ms": we,
                            "text": " ".join(_word_text(w) for w in words[i:i + len(parts)]),
                            "normalized": phrase, "lang": cue_lang,
                            "confidence": round(conf, 4), "threshold": threshold,
                            "review_required": conf < threshold,
                            "auto_delete": conf >= threshold,
                            "cue_index": cue_idx,
                            "word_indices": list(range(i, i + len(parts))),
                            "timing_source": "word",
                            "filler_class": kind,
                            "reason": f"{kind} filler '{phrase}' with confidence {conf:.2f}",
                        })
                        i += len(parts)
                        matched = True
                        break
                if matched:
                    continue
                norm = norms[i]
                info = _filler_base(norm)
                if info is not None:
                    base, kind = info
                    conf = _clamp01(base * cq * _word_quality(words[i]))
                    try:
                        ws = float(words[i]["start_ms"])
                        we = float(words[i]["end_ms"])
                    except (KeyError, TypeError, ValueError):
                        ws, we = cs, ce
                    if we <= ws:
                        ws, we = cs, ce
                    out.append({
                        "kind": "filler", "start_ms": ws, "end_ms": we,
                        "text": _word_text(words[i]), "normalized": norm,
                        "lang": cue_lang, "confidence": round(conf, 4),
                        "threshold": threshold,
                        "review_required": conf < threshold,
                        "auto_delete": conf >= threshold,
                        "cue_index": cue_idx, "word_indices": [i],
                        "timing_source": "word", "filler_class": kind,
                        "reason": f"{kind} filler '{norm}' with confidence {conf:.2f}",
                    })
                i += 1
            continue
        # No word timings: detect whole-cue fillers or estimate token spans.
        tokens = _norm_token(text).split()
        if not tokens:
            continue
        whole = _norm_token(text)
        info = _filler_base(whole)
        if info is not None:
            base, kind = info
            conf = _clamp01(base * cq * 0.88)
            out.append({
                "kind": "filler", "start_ms": cs, "end_ms": ce,
                "text": text, "normalized": whole, "lang": cue_lang,
                "confidence": round(conf, 4), "threshold": threshold,
                "review_required": conf < threshold,
                "auto_delete": conf >= threshold,
                "cue_index": cue_idx, "word_indices": [],
                "timing_source": "cue", "filler_class": kind,
                "reason": f"{kind} filler cue '{whole}' with confidence {conf:.2f}",
            })
            continue
        # Mixed cue without word timing: report estimate for review only.
        total_chars = max(1, sum(len(t) for t in tokens))
        cursor = 0
        token_spans: list[tuple[str, float, float]] = []
        for token in tokens:
            frac_a = cursor / total_chars
            cursor += len(token)
            frac_b = cursor / total_chars
            token_spans.append((token, cs + (ce - cs) * frac_a, cs + (ce - cs) * frac_b))
        i = 0
        while i < len(token_spans):
            norm = token_spans[i][0]
            info = _filler_base(norm)
            if info is None:
                i += 1
                continue
            base, kind = info
            conf = _clamp01(base * cq * 0.88 * 0.6)
            out.append({
                "kind": "filler", "start_ms": round(token_spans[i][1], 3),
                "end_ms": round(token_spans[i][2], 3),
                "text": text, "normalized": norm, "lang": cue_lang,
                "confidence": round(conf, 4), "threshold": threshold,
                "review_required": True, "auto_delete": False,
                "cue_index": cue_idx, "word_indices": [],
                "timing_source": "estimated_no_words", "filler_class": kind,
                "reason": ("estimated filler timing without word timestamps "
                           f"(confidence {conf:.2f}; review required)"),
            })
            i += 1
    out.sort(key=lambda item: (float(item["start_ms"]), float(item["end_ms"])))
    return out


def _sentence_units(cues: list[dict], lang: str) -> list[dict]:
    units: list[dict] = []
    for cue_idx, cue in enumerate(cues or []):
        if not isinstance(cue, dict):
            continue
        try:
            cs, ce = float(cue["start_ms"]), float(cue["end_ms"])
        except (KeyError, TypeError, ValueError):
            continue
        text = str(cue.get("text", "")).strip()
        if not text or ce <= cs:
            continue
        parts = [p.strip() for p in _SENTENCE_SPLIT.split(text) if p.strip()]
        if len(parts) <= 1:
            units.append({"start_ms": cs, "end_ms": ce, "text": text,
                          "cue_index": cue_idx, "lang": cue.get("lang") or lang or "und"})
            continue
        # Split multi-sentence cues proportionally by character length.
        total = max(1, sum(len(p) for p in parts))
        cursor = 0.0
        for part in parts:
            frac_a = cursor / total
            cursor += len(part)
            frac_b = cursor / total
            units.append({
                "start_ms": cs + (ce - cs) * frac_a,
                "end_ms": cs + (ce - cs) * frac_b,
                "text": part, "cue_index": cue_idx,
                "lang": cue.get("lang") or lang or "und",
            })
    return units


def _norm_sentence(text: str) -> str:
    return " ".join(_norm_token(text).split())


def detect_repeated_sentences(cues: list[dict], *, lang: str = "",
                              min_confidence: float = 0.75,
                              max_gap_ms: float = 15000.0) -> list[dict]:
    """Detect repeated sentences, marking later occurrences for review/cut.

    Confidence reflects exact normalized match, sentence length, temporal
    proximity, and cue decode quality. Short or far-apart repeats fall below
    the threshold and stay preserved for human review.
    """
    threshold = _clamp01(min_confidence)
    units = _sentence_units(cues, lang)
    groups: dict[str, list[dict]] = {}
    for unit in units:
        norm = _norm_sentence(unit["text"])
        if len(norm) < 2:
            continue
        groups.setdefault(norm, []).append(unit)
    out: list[dict] = []
    for norm, occs in groups.items():
        if len(occs) < 2:
            continue
        occs.sort(key=lambda u: (float(u["start_ms"]), float(u["end_ms"])))
        tokens = norm.split()
        first = occs[0]
        base = 0.92 if len(tokens) >= 4 else (0.7 if len(tokens) >= 2 else 0.45)
        for prev, occ in zip(occs, occs[1:]):
            gap = max(0.0, float(occ["start_ms"]) - float(prev["end_ms"]))
            if gap <= 3000:
                proximity = 1.0
            elif gap <= max_gap_ms:
                proximity = 0.85
            else:
                proximity = 0.6
            cue = cues[occ["cue_index"]] if isinstance(cues, list) and occ["cue_index"] < len(cues) else {}
            quality = _cue_quality(cue) if isinstance(cue, dict) else 1.0
            conf = _clamp01(base * proximity * quality)
            out.append({
                "kind": "repeat", "start_ms": round(float(occ["start_ms"]), 3),
                "end_ms": round(float(occ["end_ms"]), 3),
                "text": occ["text"], "normalized": norm,
                "lang": occ.get("lang", lang or "und"),
                "confidence": round(conf, 4), "threshold": threshold,
                "review_required": conf < threshold, "auto_delete": conf >= threshold,
                "cue_index": occ["cue_index"],
                "first_occurrence_ms": round(float(first["start_ms"]), 3),
                "gap_ms": round(gap, 3),
                "timing_source": "sentence",
                "reason": (f"repeat of earlier sentence ({len(tokens)} tokens, "
                           f"{gap / 1000:.1f}s later, confidence {conf:.2f})"),
            })
    out.sort(key=lambda item: (float(item["start_ms"]), float(item["end_ms"])))
    return out


def detect_cleanup_candidates(cues: list[dict], *, lang: str = "",
                              min_confidence: float = 0.75,
                              include_repeats: bool = True) -> dict[str, Any]:
    fillers = detect_fillers(cues, lang=lang, min_confidence=min_confidence)
    repeats = (detect_repeated_sentences(cues, lang=lang,
                                         min_confidence=min_confidence)
               if include_repeats else [])
    candidates = sorted(fillers + repeats,
                        key=lambda item: (float(item["start_ms"]), float(item["end_ms"])))
    return {
        "fillers": fillers,
        "repeats": repeats,
        "candidates": candidates,
        "accepted": [c for c in candidates if c["confidence"] >= min_confidence],
        "review_required": [c for c in candidates if c["confidence"] < min_confidence],
        "min_confidence": min_confidence,
        "note": ("candidates are deterministic signals; review_required items are "
                 "preserved and never auto-deleted"),
    }


# ---------------------------------------------------------------------------
# Compiler: cuts -> split_at + ripple_delete + caption retiming
# ---------------------------------------------------------------------------


def _merge_cuts(cuts: list[tuple[int, int]]) -> list[tuple[int, int]]:
    valid = sorted((int(a), int(b)) for a, b in cuts if int(b) > int(a))
    merged: list[tuple[int, int]] = []
    for a, b in valid:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def _alloc_right_id(project: Project, track_id: str, counter: int) -> str:
    existing = {c.id for t in project.tracks for c in t.clips}
    safe_track = "".join(ch for ch in track_id if ch.isalnum()) or "trk"
    while True:
        cand = f"te_{safe_track}_{counter}"[:64]
        counter += 1
        if cand not in existing:
            return cand


def _map_new_range_to_original(
    new_start: int, new_end: int, cuts: list[tuple[int, int]],
    timeline_end: int,
) -> tuple[int, int] | None:
    """Map a surviving new-timeline interval back to its original interval."""
    spans: list[tuple[int, int, int, int]] = []
    cursor = 0
    removed = 0
    for a, b in cuts:
        a = min(a, timeline_end)
        b = min(b, timeline_end)
        if a > cursor:
            spans.append((cursor, a, cursor - removed, a - removed))
        if b > a:
            removed += b - a
        cursor = max(cursor, b)
    if cursor < timeline_end:
        spans.append((cursor, timeline_end, cursor - removed, timeline_end - removed))
    for os_, _oe, ns, ne in spans:
        if ns <= new_start and new_end <= ne:
            delta = new_start - ns
            return os_ + delta, os_ + delta + (new_end - new_start)
    return None


def _remap_caption_words(
    words: list,
    orig_clip: Clip,
    orig_piece: tuple[int, int],
    new_duration_frames: int,
    fps: Fraction,
) -> list[dict[str, Any]]:
    if not words:
        return []
    orig_start = int(orig_clip.start_frame)
    po_s, po_e = orig_piece
    out: list[dict[str, Any]] = []
    prev_end = 0
    dur_ms = int(round(float(Fraction(new_duration_frames) * 1000 / fps)))
    for word in words:
        if not isinstance(word, dict):
            continue
        try:
            ws_ms = float(word["start_ms"])
            we_ms = float(word["end_ms"])
        except (KeyError, TypeError, ValueError):
            continue
        if we_ms <= ws_ms:
            continue
        w_abs_s = Fraction(orig_start) + Fraction(str(ws_ms)) * fps / 1000
        w_abs_e = Fraction(orig_start) + Fraction(str(we_ms)) * fps / 1000
        a = max(w_abs_s, Fraction(po_s))
        b = min(w_abs_e, Fraction(po_e))
        if b <= a:
            continue
        new_s = int(round(float((a - po_s) * 1000 / fps)))
        new_e = int(round(float((b - po_s) * 1000 / fps)))
        new_s = max(prev_end, min(new_s, dur_ms))
        new_e = max(new_s, min(new_e, dur_ms))
        if new_e <= new_s and new_s < dur_ms:
            new_e = new_s + 1
        if new_e <= new_s:
            continue
        out.append({**word, "start_ms": new_s, "end_ms": new_e})
        prev_end = new_e
    return out


def _compile_track_cuts(
    project: Project,
    track_id: str,
    cuts: list[tuple[int, int]],
    *,
    retime_captions: bool,
    proj_rate: Fraction,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from vidcraft.timeline.transaction import apply_ops

    ops: list[dict[str, Any]] = []
    sim = project.model_copy(deep=True)
    counter = 1
    timeline_end = max((c.start_frame + c.duration_frames
                        for c in project.track(track_id).clips), default=0)
    for a, b in reversed(cuts):
        try:
            track = sim.track(track_id)
        except KeyError:
            break
        targets = sorted(
            (c for c in track.clips
             if c.start_frame < b and c.start_frame + c.duration_frames > a),
            key=lambda c: (c.start_frame, c.id), reverse=True,
        )
        for snapshot in targets:
            try:
                _t, clip = sim.find_clip(snapshot.id)
            except KeyError:
                continue
            s = clip.start_frame
            e = clip.start_frame + clip.duration_frames
            ov_s, ov_e = max(a, s), min(b, e)
            if ov_s >= ov_e:
                continue
            if ov_s == s and ov_e == e:
                op = {"op": "ripple_delete", "clip_id": clip.id}
            elif ov_s == s:
                right_id = _alloc_right_id(sim, track_id, counter)
                counter += 1
                split_op = {"op": "split_at", "clip_id": clip.id,
                            "at_frame": ov_e, "right_clip_id": right_id}
                ops.append(split_op)
                sim, _ = apply_ops(sim, [split_op])
                op = {"op": "ripple_delete", "clip_id": clip.id}
            elif ov_e == e:
                right_id = _alloc_right_id(sim, track_id, counter)
                counter += 1
                split_op = {"op": "split_at", "clip_id": clip.id,
                            "at_frame": ov_s, "right_clip_id": right_id}
                ops.append(split_op)
                sim, _ = apply_ops(sim, [split_op])
                op = {"op": "ripple_delete", "clip_id": right_id}
            else:
                right_id = _alloc_right_id(sim, track_id, counter)
                counter += 1
                split_op = {"op": "split_at", "clip_id": clip.id,
                            "at_frame": ov_s, "right_clip_id": right_id}
                ops.append(split_op)
                sim, _ = apply_ops(sim, [split_op])
                right2_id = _alloc_right_id(sim, track_id, counter)
                counter += 1
                split_op2 = {"op": "split_at", "clip_id": right_id,
                             "at_frame": ov_e, "right_clip_id": right2_id}
                ops.append(split_op2)
                sim, _ = apply_ops(sim, [split_op2])
                op = {"op": "ripple_delete", "clip_id": right_id}
            ops.append(op)
            sim, _ = apply_ops(sim, [op])
    retimed: list[dict[str, Any]] = []
    if retime_captions:
        try:
            sim_track = sim.track(track_id)
        except KeyError:
            sim_track = Track(id=track_id, type="text", clips=[])
        if sim_track.type == "text":
            orig_clips = list(project.track(track_id).clips)
            for clip in sorted(sim_track.clips, key=lambda c: (c.start_frame, c.id)):
                if not clip.words:
                    continue
                orig_clip = None
                orig_piece = None
                mapped = _map_new_range_to_original(
                    clip.start_frame, clip.start_frame + clip.duration_frames,
                    cuts, timeline_end,
                )
                if mapped is not None:
                    os_, oe = mapped
                    for oc in orig_clips:
                        oc_end = oc.start_frame + oc.duration_frames
                        if oc.start_frame <= os_ and oe <= oc_end:
                            orig_clip = oc
                            orig_piece = (os_, oe)
                            break
                if orig_clip is None or orig_piece is None:
                    continue
                words = _remap_caption_words(
                    clip.words, orig_clip, orig_piece,
                    clip.duration_frames, proj_rate,
                )
                changed = len(words) != len(clip.words) or any(
                    a.get("start_ms") != b.get("start_ms") or a.get("end_ms") != b.get("end_ms")
                    for a, b in zip(words, clip.words)
                )
                split_piece = (orig_piece[1] - orig_piece[0]) != orig_clip.duration_frames
                if split_piece or changed:
                    if words:
                        ops.append({"op": "caption_words", "clip_id": clip.id,
                                    "words": words, "mode": "replace"})
                        retimed.append({"clip_id": clip.id, "words": len(words),
                                        "start_frame": clip.start_frame,
                                        "duration_frames": clip.duration_frames})
    return ops, {"track_id": track_id, "ops": len(ops), "retimed_captions": retimed}


def _track_ids_for_cut(project: Project, sync_tracks: list[str] | None,
                       primary_track: str) -> list[str]:
    if sync_tracks is not None:
        ids = list(dict.fromkeys([primary_track, *sync_tracks]))
        for tid in ids:
            project.track(tid)
        return ids
    return [t.id for t in project.tracks if t.type in ("video", "audio", "text", "overlay")]


def compile_cut_ops(
    project: Project,
    cuts: list[tuple[int, int]],
    *,
    primary_track: str = "V1",
    sync_tracks: list[str] | None = None,
    retime_captions: bool = True,
) -> dict[str, Any]:
    """Compile timeline cuts across linked tracks into standard atomic ops."""
    merged = _merge_cuts(cuts)
    if not merged:
        raise err("SCHEMA", "No transcript cut ranges mapped to the timeline")
    proj_rate = Fraction(int(project.timebase.fps_num),
                         max(int(project.timebase.fps_den), 1))
    tracks = _track_ids_for_cut(project, sync_tracks, primary_track)
    all_ops: list[dict[str, Any]] = []
    per_track: list[dict[str, Any]] = []
    for tid in tracks:
        track = project.track(tid)
        if track.locked and any(c.start_frame < b and c.start_frame + c.duration_frames > a
                                for c in track.clips for a, b in merged):
            raise err("POLICY", f"Track {tid} is locked; unlock before transcript edits",
                      location={"track_id": tid},
                      suggestions=[{"op": "set_lock", "track_id": tid, "locked": False}])
        t_ops, info = _compile_track_cuts(
            project, tid, merged, retime_captions=retime_captions,
            proj_rate=proj_rate,
        )
        all_ops.extend(t_ops)
        per_track.append(info)
    from vidcraft.timeline.transaction import apply_ops

    nxt, impact = apply_ops(project, all_ops)
    if nxt.duration_frames() <= 0:
        raise err("SCHEMA", "Transcript edit would remove the entire timeline",
                  location={"cuts": [[a, b] for a, b in merged]},
                  suggestions=[{"hint": "keep at least one clip or use trim_sentence"}])
    return {
        "ops": all_ops,
        "cuts": [[a, b] for a, b in merged],
        "tracks": per_track,
        "projected_duration_frames": nxt.duration_frames(),
        "impact": impact,
    }


def compile_delete_by_transcript(
    project: Project,
    *,
    cues: list[dict] | None = None,
    asset_id: str = "",
    cue_indices: list[int] | None = None,
    ranges_ms: list[dict[str, Any]] | None = None,
    candidates: list[dict[str, Any]] | None = None,
    min_confidence: float | None = None,
    track_id: str = "V1",
    sync_tracks: list[str] | None = None,
    retime_captions: bool = True,
) -> dict[str, Any]:
    """Pure compiler: delete transcript cues/ranges from video+audio+captions."""
    mapper = TranscriptTimelineMapper(project, track_id, asset_id=asset_id)
    selected_ms: list[dict[str, Any]] = []
    skipped_review: list[dict[str, Any]] = []
    if candidates is not None:
        threshold = 0.0 if min_confidence is None else float(min_confidence)
        for cand in candidates:
            conf = float(cand.get("confidence", 1.0))
            if conf < threshold:
                skipped_review.append({**cand, "review_required": True})
                continue
            selected_ms.append({
                "start_ms": float(cand["start_ms"]),
                "end_ms": float(cand["end_ms"]),
                "reason": cand.get("reason", ""),
                "kind": cand.get("kind", "candidate"),
            })
    for item in ranges_ms or []:
        try:
            a, b = float(item["start_ms"]), float(item["end_ms"])
        except (KeyError, TypeError, ValueError):
            raise err("SCHEMA", "ranges_ms entries need numeric start_ms/end_ms") from None
        if b <= a or a < 0:
            raise err("SCHEMA", "ranges_ms entries need 0 <= start_ms < end_ms",
                      location={"start_ms": a, "end_ms": b})
        if item.get("confidence") is not None and min_confidence is not None:
            if float(item["confidence"]) < float(min_confidence):
                skipped_review.append({**item, "review_required": True})
                continue
        selected_ms.append({"start_ms": a, "end_ms": b,
                            "reason": item.get("reason", "explicit_range"),
                            "kind": item.get("kind", "range")})
    if cue_indices:
        if cues is None:
            raise err("SCHEMA", "cue_indices requires transcript cues")
        for idx in cue_indices:
            if not isinstance(idx, int) or idx < 0 or idx >= len(cues):
                raise err("SCHEMA", f"cue index {idx} out of range",
                          location={"cue_index": idx})
            cue = cues[idx]
            selected_ms.append({
                "start_ms": float(cue["start_ms"]), "end_ms": float(cue["end_ms"]),
                "reason": f"delete cue {idx}", "kind": "cue", "cue_index": idx,
            })
    if not selected_ms:
        raise err("SCHEMA", "No transcript edits selected",
                  details={"skipped_review": len(skipped_review)})
    frame_cuts: list[tuple[int, int]] = []
    mapped: list[dict[str, Any]] = []
    for item in selected_ms:
        spans = mapper.map_source_interval_to_frames(item["start_ms"], item["end_ms"])
        if not spans:
            continue
        for span in spans:
            frame_cuts.append((int(span["start_frame"]), int(span["end_frame"])))
        mapped.append({**item, "spans": spans})
    if not frame_cuts:
        raise err("SCHEMA", "Selected transcript ranges do not map onto the current timeline",
                  details={"selected": len(selected_ms)})
    compiled = compile_cut_ops(
        project, frame_cuts, primary_track=track_id,
        sync_tracks=sync_tracks, retime_captions=retime_captions,
    )
    compiled.update({
        "selected": mapped,
        "skipped_review": skipped_review,
        "deleted_ranges_ms": [{"start_ms": m["start_ms"], "end_ms": m["end_ms"]}
                              for m in selected_ms],
    })
    return compiled


def compile_trim_sentence(
    project: Project,
    start_ms: float,
    end_ms: float,
    *,
    asset_id: str = "",
    track_id: str = "V1",
    sync_tracks: list[str] | None = None,
    retime_captions: bool = True,
) -> dict[str, Any]:
    """Keep only [start_ms, end_ms] by deleting everything before/after it."""
    mapper = TranscriptTimelineMapper(project, track_id, asset_id=asset_id)
    span = mapper.map_source_interval_to_frames(start_ms, end_ms)
    if not span:
        raise err("SCHEMA", "Sentence range does not map onto the current timeline",
                  location={"start_ms": start_ms, "end_ms": end_ms})
    keep_start = min(int(s["start_frame"]) for s in span)
    keep_end = max(int(s["end_frame"]) for s in span)
    timeline_end = max((c.start_frame + c.duration_frames
                        for t in project.tracks if t.type in ("video", "audio", "text")
                        for c in t.clips), default=0)
    cuts: list[tuple[int, int]] = []
    if keep_start > 0:
        cuts.append((0, keep_start))
    if keep_end < timeline_end:
        cuts.append((keep_end, timeline_end))
    if not cuts:
        raise err("SCHEMA", "Sentence already spans the entire timeline")
    compiled = compile_cut_ops(
        project, cuts, primary_track=track_id, sync_tracks=sync_tracks,
        retime_captions=retime_captions,
    )
    compiled.update({
        "keep_range_ms": [float(start_ms), float(end_ms)],
        "keep_frames": [keep_start, keep_end],
        "deleted_ranges_ms": [],
    })
    return compiled


# ---------------------------------------------------------------------------
# High-level services (standard transaction semantics)
# ---------------------------------------------------------------------------


def _load_cues_for_edit(s: Settings, project_id: str, asset_id: str,
                        transcript_cues: list[dict] | None) -> tuple[list[dict], dict | None]:
    if transcript_cues is not None:
        return [dict(c) for c in transcript_cues], None
    if not asset_id:
        raise err("SCHEMA", "Pass asset_id or transcript_cues")
    from vidcraft.media import transcripts as _tr

    view = _tr.load_editable_transcript(s, project_id, asset_id)
    return list(view.get("cues") or []), view


def delete_by_transcript(
    s: Settings,
    project_id: str,
    *,
    asset_id: str = "",
    cue_indices: list[int] | None = None,
    ranges_ms: list[dict[str, Any]] | None = None,
    cleanup: str = "none",
    transcript_cues: list[dict] | None = None,
    min_confidence: float = 0.75,
    include_review: bool = False,
    track_id: str = "V1",
    sync_tracks: list[str] | None = None,
    retime_captions: bool = True,
    dry_run: bool = False,
    base_revision: int | None = None,
    request_id: str = "",
    update_transcript_view: bool = True,
    lang: str = "",
    include_repeats: bool = True,
) -> dict[str, Any]:
    """Delete transcript sentences/fillers atomically with synced captions."""
    from vidcraft.app.transactions import commit_ops
    from vidcraft.storage.store import load_project

    try:
        project = load_project(s, project_id)
        cues, view = _load_cues_for_edit(s, project_id, asset_id, transcript_cues)
        candidates: list[dict[str, Any]] = []
        if cleanup not in ("none", "fillers", "repeats", "all"):
            raise err("SCHEMA", "cleanup must be none|fillers|repeats|all",
                      location={"cleanup": cleanup})
        if cleanup in ("fillers", "all"):
            candidates.extend(detect_fillers(cues, lang=lang, min_confidence=min_confidence))
        if cleanup in ("repeats", "all") and include_repeats:
            candidates.extend(detect_repeated_sentences(cues, lang=lang,
                                                        min_confidence=min_confidence))
        if (cleanup != "none" and not cue_indices and not ranges_ms
                and not include_review):
            eligible = [c for c in candidates
                        if float(c.get("confidence", 0.0)) >= float(min_confidence)]
            if not eligible:
                skipped = [c for c in candidates
                           if float(c.get("confidence", 0.0)) < float(min_confidence)]
                return {
                    "ok": True,
                    "data": {
                        "no_op": True, "dry_run": dry_run, "op_count": 0,
                        "cuts": [], "ops": [], "selected": [],
                        "skipped_review": skipped,
                        "would_be_revision": project.revision + (0 if dry_run else 1),
                        "note": ("no high-confidence cleanup candidates; "
                                 "low-confidence segments preserved for review"),
                    },
                    "revision": project.revision,
                    "warnings": [],
                    "next_actions": ["timeline_get"],
                }
        try:
            plan = compile_delete_by_transcript(
                project,
                cues=cues,
                asset_id=asset_id,
                cue_indices=cue_indices,
                ranges_ms=ranges_ms,
                candidates=candidates if cleanup != "none" else None,
                min_confidence=0.0 if (include_review and cleanup != "none") else
                (min_confidence if cleanup != "none" else None),
                track_id=track_id,
                sync_tracks=sync_tracks,
                retime_captions=retime_captions,
            )
        except DomainError:
            # A replay of an applied request may no longer map (the source
            # range is already cut out); replay the durable journal result.
            if request_id and not dry_run:
                from vidcraft.storage import idempotency as _idem

                prior = _idem.lookup(s, project_id, request_id)
                if prior is not None and str(prior.get("status") or "committed") == "committed":
                    replayed = dict(prior.get("result") or {})
                    replayed["idempotent_replay"] = True
                    rev = int(replayed.get("new_revision", prior.get("base_revision", 0)))
                    return {
                        "ok": True, "data": replayed, "revision": rev,
                        "warnings": [],
                        "next_actions": ["video_preview", "timeline_history"],
                    }
            raise
        result = commit_ops(
            s, project_id, plan["ops"],
            base_revision=base_revision, request_id=request_id,
            dry_run=dry_run,
            next_actions=["video_preview", "timeline_history"],
        )
        data = dict(result["data"])
        data.update({
            "ops": plan["ops"] if dry_run else [
                {"op": op.get("op"), "clip_id": op.get("clip_id")}
                for op in plan["ops"]
            ],
            "op_count": len(plan["ops"]),
            "cuts": plan["cuts"],
            "selected": plan["selected"],
            "skipped_review": plan.get("skipped_review", []),
            "deleted_ranges_ms": plan.get("deleted_ranges_ms", []),
            "track_effects": plan["tracks"],
        })
        if (not dry_run and not data.get("idempotent_replay")
                and asset_id and update_transcript_view):
            from vidcraft.media import transcripts as _tr

            deleted = plan.get("deleted_ranges_ms", [])
            if deleted:
                try:
                    view_report = _tr.update_editable_transcript_after_cut(
                        s, project_id, asset_id, deleted,
                        project_revision=int(result["revision"]),
                        reason=f"delete_by_transcript:{cleanup}",
                    )
                    data["editable_transcript"] = view_report
                    data["raw_transcript_preserved"] = True
                except DomainError as exc:
                    data["editable_transcript_warning"] = exc.payload
            if view is not None:
                data["source_view_revision"] = view.get("view_revision", 0)
        return {**result, "data": data}
    except DomainError as exc:
        return exc.envelope()


def trim_sentence(
    s: Settings,
    project_id: str,
    start_ms: float,
    end_ms: float,
    *,
    asset_id: str = "",
    track_id: str = "V1",
    sync_tracks: list[str] | None = None,
    retime_captions: bool = True,
    dry_run: bool = False,
    base_revision: int | None = None,
    request_id: str = "",
) -> dict[str, Any]:
    """Keep only the transcript sentence range and remove before/after."""
    from vidcraft.app.transactions import commit_ops
    from vidcraft.storage.store import load_project

    try:
        project = load_project(s, project_id)
        plan = compile_trim_sentence(
            project, start_ms, end_ms, asset_id=asset_id,
            track_id=track_id, sync_tracks=sync_tracks,
            retime_captions=retime_captions,
        )
        result = commit_ops(
            s, project_id, plan["ops"], base_revision=base_revision,
            request_id=request_id, dry_run=dry_run,
            next_actions=["video_preview", "timeline_history"],
        )
        data = dict(result["data"])
        data.update({
            "op_count": len(plan["ops"]),
            "ops": plan["ops"] if dry_run else [
                {"op": op.get("op"), "clip_id": op.get("clip_id")}
                for op in plan["ops"]
            ],
            "cuts": plan["cuts"],
            "keep_range_ms": plan["keep_range_ms"],
            "keep_frames": plan["keep_frames"],
            "track_effects": plan["tracks"],
        })
        return {**result, "data": data}
    except DomainError as exc:
        return exc.envelope()


# ---------------------------------------------------------------------------
# Enhanced silence cleanup (natural pause + breath preservation)
# ---------------------------------------------------------------------------


def _to_ms_range(item: dict) -> tuple[Fraction, Fraction] | None:
    if "start_ms" in item or "end_ms" in item:
        try:
            a = Fraction(str(float(item.get("start_ms", 0))))
            b = Fraction(str(float(item.get("end_ms", 0))))
        except (TypeError, ValueError):
            return None
    else:
        try:
            a = Fraction(str(float(item.get("start", 0)))) * 1000
            b = Fraction(str(float(item.get("end", 0)))) * 1000
        except (TypeError, ValueError):
            return None
    return (a, b) if b > a else None


def _subtract_ranges(spans: list[tuple[Fraction, Fraction]],
                     protected: list[tuple[Fraction, Fraction]]) -> list[tuple[Fraction, Fraction]]:
    result = list(spans)
    for pa, pb in protected:
        nxt: list[tuple[Fraction, Fraction]] = []
        for a, b in result:
            if pb <= a or pa >= b:
                nxt.append((a, b))
                continue
            if pa > a:
                nxt.append((a, min(pa, b)))
            if pb < b:
                nxt.append((max(pb, a), b))
        result = [(a, b) for a, b in nxt if b > a]
    return result


def build_enhanced_silence_ranges(
    silence_ranges: list[dict],
    *,
    fps_num: int = 30,
    fps_den: int = 1,
    padding_ms: float = 80.0,
    min_silence_ms: float = 250.0,
    breath_ranges: list[dict] | None = None,
    protected_ranges_ms: list[dict] | None = None,
    clip_duration_frames: int | None = None,
) -> dict[str, Any]:
    """Turn detected silence into padded, breath-preserving remove_silence ranges.

    Existing ``remove_silence`` semantics are untouched: output ranges are
    clip-local half-open integer frame spans ``{start_frame, end_frame}``.
    ``padding_ms`` keeps natural pauses on both sides; spans shorter than
    ``min_silence_ms`` after padding are kept; breath/protected windows are
    subtracted from the removal ranges.
    """
    fps = Fraction(int(fps_num), max(int(fps_den), 1))
    pad = Fraction(str(float(max(0.0, padding_ms))))
    min_keep = Fraction(str(float(max(0.0, min_silence_ms))))
    work: list[tuple[Fraction, Fraction]] = []
    for item in silence_ranges or []:
        rng = _to_ms_range(item)
        if rng is None:
            continue
        a, b = rng
        a2, b2 = a + pad, b - pad
        if b2 - a2 < min_keep or b2 <= a2:
            continue
        work.append((a2, b2))
    protected: list[tuple[Fraction, Fraction]] = []
    for item in (breath_ranges or []) + (protected_ranges_ms or []):
        rng = _to_ms_range(item)
        if rng is not None:
            protected.append(rng)
    work = _subtract_ranges(work, protected)
    work.sort()
    merged: list[tuple[Fraction, Fraction]] = []
    for a, b in work:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    frames: list[dict[str, int]] = []
    for a, b in merged:
        start_f = int((a * fps / 1000).numerator // (a * fps / 1000).denominator)
        end_f = int((b * fps / 1000).numerator // (b * fps / 1000).denominator)
        start_f = max(0, start_f)
        if clip_duration_frames is not None:
            end_f = min(int(clip_duration_frames), end_f)
        if end_f <= start_f:
            continue
        frames.append({"start_frame": start_f, "end_frame": end_f})
    return {
        "ranges": frames,
        "range_count": len(frames),
        "removed_frames": sum(r["end_frame"] - r["start_frame"] for r in frames),
        "padding_ms": padding_ms,
        "min_silence_ms": min_silence_ms,
        "protected_ranges_ms": [
            {"start_ms": float(a), "end_ms": float(b)} for a, b in protected
        ],
        "semantics": "clip-local half-open [start_frame, end_frame) for remove_silence",
    }


def enhance_silence_ranges(silence_ranges: list[dict], **kwargs: Any) -> dict[str, Any]:
    return build_enhanced_silence_ranges(silence_ranges, **kwargs)


def detect_breath_windows(
    audio_path: Path,
    silence_ranges: list[dict],
    *,
    energy_threshold_db: float = -42.0,
    frame_ms: int = 20,
    sample_rate: int = 16000,
) -> list[dict[str, float]]:
    """Find low-level breath energy windows inside detected silence ranges."""
    try:
        import numpy as np
        import soundfile as sf
    except Exception:  # noqa: BLE001
        return []
    try:
        data, sr = sf.read(str(audio_path), dtype="float32", always_2d=True)
    except Exception:  # noqa: BLE001
        return []
    if data.size == 0 or sr <= 0:
        return []
    mono = data.mean(axis=1)
    hop = max(1, int(sr * float(frame_ms) / 1000.0))
    frames: list[tuple[int, int, float]] = []
    for start in range(0, len(mono), hop):
        chunk = mono[start:start + hop]
        if chunk.size == 0:
            continue
        rms = float(np.sqrt(np.mean(chunk * chunk)))
        db = 20.0 * math.log10(max(rms, 1e-9))
        frames.append((start, start + len(chunk), db))
    out: list[dict[str, float]] = []
    thresh = float(energy_threshold_db)
    for item in silence_ranges or []:
        rng = _to_ms_range(item)
        if rng is None:
            continue
        a_ms, b_ms = float(rng[0]), float(rng[1])
        cur_start: float | None = None
        cur_end: float | None = None
        for s_idx, e_idx, db in frames:
            s_ms = s_idx * 1000.0 / sr
            e_ms = e_idx * 1000.0 / sr
            if e_ms <= a_ms or s_ms >= b_ms:
                continue
            if db >= thresh:
                if cur_start is None:
                    cur_start = max(a_ms, s_ms)
                cur_end = min(b_ms, e_ms)
            elif cur_start is not None and cur_end is not None:
                out.append({"start_ms": round(cur_start, 3), "end_ms": round(cur_end, 3)})
                cur_start = cur_end = None
        if cur_start is not None and cur_end is not None and cur_end > cur_start:
            out.append({"start_ms": round(cur_start, 3), "end_ms": round(cur_end, 3)})
    # Merge touching breath windows.
    merged: list[dict[str, float]] = []
    for item in sorted(out, key=lambda x: x["start_ms"]):
        if merged and item["start_ms"] <= merged[-1]["end_ms"]:
            merged[-1]["end_ms"] = max(merged[-1]["end_ms"], item["end_ms"])
        else:
            merged.append(dict(item))
    return merged


def enhanced_silence_cleanup(
    s: Settings,
    project_id: str,
    clip_id: str,
    *,
    threshold_db: float = -35.0,
    min_silence_sec: float = 0.4,
    padding_ms: float = 80.0,
    min_silence_ms: float = 250.0,
    energy_threshold_db: float = -42.0,
    protect_breaths: bool = True,
    linked_clip_ids: list[str] | None = None,
    dry_run: bool = False,
    base_revision: int | None = None,
    request_id: str = "",
) -> dict[str, Any]:
    """Compile and apply enhanced remove_silence using existing op semantics."""
    from vidcraft.app.assets import _resolve_asset, get_assets_manifest
    from vidcraft.app.transactions import commit_ops
    from vidcraft.render.scan import scan_silence
    from vidcraft.storage.store import load_project

    try:
        project = load_project(s, project_id)
        try:
            track, clip = project.find_clip(clip_id)
        except KeyError:
            raise err("NOT_FOUND", f"Clip {clip_id} not found",
                      location={"clip_id": clip_id}) from None
        manifest = get_assets_manifest(s, project_id)
        info = manifest.get(clip.asset_id)
        if info is None:
            raise err("NOT_FOUND", "Clip has no ingested asset",
                      location={"clip_id": clip_id, "asset_id": clip.asset_id})
        path = _resolve_asset(s, project_id, info)
        if not path.exists():
            raise err("ASSET_OFFLINE", f"Asset {clip.asset_id} is offline",
                      location={"asset_id": clip.asset_id})
        raw_silence = scan_silence(s, path, threshold_db=threshold_db,
                                   min_sec=min_silence_sec)
        pr = Fraction(int(project.timebase.fps_num),
                      max(int(project.timebase.fps_den), 1))
        sr = _clip_src_rate(pr, clip)
        speed = _clip_speed(clip)
        local_ms: list[dict[str, float]] = []
        for item in raw_silence:
            # Source-time seconds -> source frames -> clip-local output frames.
            a_frames_src = Fraction(str(float(item["start"]))) * sr
            b_frames_src = Fraction(str(float(item["end"]))) * sr
            a_frames = (a_frames_src - int(clip.src_in)) * pr / (speed * sr)
            b_frames = (b_frames_src - int(clip.src_in)) * pr / (speed * sr)
            a_ms = float(a_frames * 1000 / pr)
            b_ms = float(b_frames * 1000 / pr)
            if b_ms <= 0 or a_ms >= clip.duration_frames * 1000 / float(pr):
                continue
            local_ms.append({"start_ms": max(0.0, a_ms),
                             "end_ms": min(clip.duration_frames * 1000 / float(pr), b_ms)})
        breaths: list[dict[str, float]] = []
        if protect_breaths:
            breath_src = detect_breath_windows(path, raw_silence,
                                               energy_threshold_db=energy_threshold_db)
            for item in breath_src:
                a_frames = (Fraction(str(item["start_ms"])) * sr / 1000
                            - int(clip.src_in)) * pr / (speed * sr)
                b_frames = (Fraction(str(item["end_ms"])) * sr / 1000
                            - int(clip.src_in)) * pr / (speed * sr)
                a_ms = float(a_frames * 1000 / pr)
                b_ms = float(b_frames * 1000 / pr)
                if b_ms > 0 and a_ms < clip.duration_frames * 1000 / float(pr):
                    breaths.append({"start_ms": max(0.0, a_ms),
                                    "end_ms": min(clip.duration_frames * 1000 / float(pr), b_ms)})
        plan = build_enhanced_silence_ranges(
            local_ms, fps_num=project.timebase.fps_num,
            fps_den=project.timebase.fps_den,
            padding_ms=padding_ms, min_silence_ms=min_silence_ms,
            breath_ranges=breaths,
            clip_duration_frames=clip.duration_frames,
        )
        if not plan["ranges"]:
            raise err("SCHEMA", "No silence spans remain after padding/breath protection",
                      location={"clip_id": clip_id})
        ops: list[dict[str, Any]] = [{
            "op": "remove_silence", "clip_id": clip_id,
            "ranges": plan["ranges"], "label": "enhanced_silence",
        }]
        # Linked clips on other tracks (same timeline span) reuse the computed
        # clip-local ranges when lengths match, keeping A/V ripple in sync.
        for linked_id in linked_clip_ids or []:
            try:
                _lt, linked = project.find_clip(linked_id)
            except KeyError:
                raise err("NOT_FOUND", f"Linked clip {linked_id} not found",
                          location={"clip_id": linked_id}) from None
            ranges = plan["ranges"]
            if linked.duration_frames != clip.duration_frames:
                scale = Fraction(linked.duration_frames, max(clip.duration_frames, 1))
                ranges = [{"start_frame": int(Fraction(r["start_frame"]) * scale),
                           "end_frame": int(Fraction(r["end_frame"]) * scale)}
                          for r in ranges]
                ranges = [r for r in ranges if r["end_frame"] > r["start_frame"]]
            if ranges:
                ops.append({"op": "remove_silence", "clip_id": linked_id,
                            "ranges": ranges, "label": "enhanced_silence"})
        result = commit_ops(s, project_id, ops, base_revision=base_revision,
                            request_id=request_id, dry_run=dry_run,
                            next_actions=["video_preview"])
        data = dict(result["data"])
        data.update({
            "clip_id": clip_id, "ops": ops, "silence_ranges": raw_silence,
            "breath_windows_ms": breaths, "cleanup": plan,
            "track_id": track.id,
        })
        return {**result, "data": data}
    except DomainError as exc:
        return exc.envelope()


# ---------------------------------------------------------------------------
# Subtitle translation workflow (timing preserved)
# ---------------------------------------------------------------------------


def compile_caption_translation(
    project: Project,
    translated_cues: list[dict[str, Any]],
    *,
    source_track_id: str = "T1",
    target_track_id: str = "T2",
    lang: str = "en",
    style_id: str = "",
    mode: str = "replace",
    preserve_timing: bool = True,
) -> dict[str, Any]:
    """Compile translated caption cues while preserving source caption timing."""
    if not translated_cues:
        raise err("SCHEMA", "translated_cues must be non-empty")
    if mode not in ("replace", "append"):
        raise err("SCHEMA", "mode must replace|append")
    src_track = project.track(source_track_id)
    if src_track.type != "text":
        raise err("SCHEMA", "source_track_id must be a text track",
                  location={"track_id": source_track_id})
    source_clips = sorted(src_track.clips, key=lambda c: (c.start_frame, c.id))
    ops: list[dict[str, Any]] = []
    mapping: list[dict[str, Any]] = []
    if mode == "replace":
        try:
            tgt = project.track(target_track_id)
        except KeyError:
            tgt = None
        if tgt is not None:
            if tgt.locked:
                raise err("POLICY", f"Track {target_track_id} is locked",
                          location={"track_id": target_track_id})
            for clip in tgt.clips:
                ops.append({"op": "remove_clip", "clip_id": clip.id})
        if target_track_id == source_track_id and not any(
            o.get("op") == "remove_clip" for o in ops
        ):
            for clip in source_clips:
                ops.append({"op": "remove_clip", "clip_id": clip.id})
    removed_ids = {o.get("clip_id") for o in ops if o.get("op") == "remove_clip"}
    used_ids = {c.id for t in project.tracks for c in t.clips} - removed_ids
    for idx, item in enumerate(translated_cues):
        if not isinstance(item, dict):
            raise err("SCHEMA", f"translated_cues[{idx}] must be an object")
        text = str(item.get("text", "")).strip()
        if not text:
            raise err("SCHEMA", f"translated_cues[{idx}] needs text")
        match: Clip | None = None
        if item.get("clip_id"):
            match = next((c for c in source_clips if c.id == item["clip_id"]), None)
        elif item.get("cue_index") is not None:
            ci = int(item["cue_index"])
            if 0 <= ci < len(source_clips):
                match = source_clips[ci]
        elif preserve_timing and len(translated_cues) == len(source_clips):
            match = source_clips[idx]
        if preserve_timing and match is not None:
            start_f = match.start_frame
            dur_f = match.duration_frames
            style = style_id or match.style_id or "caption.punchy_vi"
        else:
            if "start_frame" in item and "duration_frames" in item:
                start_f = int(item["start_frame"])
                dur_f = int(item["duration_frames"])
            elif "start_ms" in item and "end_ms" in item:
                fps = Fraction(int(project.timebase.fps_num),
                               max(int(project.timebase.fps_den), 1))
                s_ms = Fraction(str(float(item["start_ms"])))
                e_ms = Fraction(str(float(item["end_ms"])))
                start_f = int((s_ms * fps / 1000).numerator // (s_ms * fps / 1000).denominator)
                e_f = int((e_ms * fps / 1000).numerator // (e_ms * fps / 1000).denominator)
                dur_f = max(1, e_f - start_f)
            elif match is not None:
                start_f, dur_f = match.start_frame, match.duration_frames
            else:
                raise err("SCHEMA", f"translated_cues[{idx}] needs timing or matching source cue")
            style = str(item.get("style_id") or style_id or (
                match.style_id if match is not None else "") or "caption.punchy_vi")
        if dur_f <= 0:
            raise err("SCHEMA", f"translated_cues[{idx}] has empty duration")
        base_id = match.id if match is not None else f"cap_{target_track_id}_{idx + 1}"
        clip_id = base_id if target_track_id == source_track_id else f"{base_id}_tr"
        while clip_id in used_ids:
            clip_id = f"{clip_id}_{idx + 1}"
        used_ids.add(clip_id)
        ops.append({
            "op": "add_text", "track_id": target_track_id,
            "clip_id": clip_id, "text": text,
            "start_frame": start_f, "duration_frames": dur_f,
            "style_id": style,
            "lang": str(item.get("lang") or lang),
        })
        if match is not None and match.font_family:
            ops.append({"op": "set_caption_font", "clip_id": clip_id,
                        "family": match.font_family})
        if item.get("words"):
            ops.append({"op": "caption_words", "clip_id": clip_id,
                        "words": item["words"], "mode": "replace"})
        mapping.append({
            "clip_id": clip_id, "source_clip_id": match.id if match else "",
            "start_frame": start_f, "duration_frames": dur_f,
            "lang": str(item.get("lang") or lang),
            "timing_preserved": bool(preserve_timing and match is not None),
        })
    return {"ops": ops, "mapping": mapping, "lang": lang}


def translate_captions(
    s: Settings,
    project_id: str,
    translated_cues: list[dict[str, Any]],
    *,
    source_track_id: str = "T1",
    target_track_id: str = "T2",
    lang: str = "en",
    style_id: str = "",
    mode: str = "replace",
    preserve_timing: bool = True,
    dry_run: bool = False,
    base_revision: int | None = None,
    request_id: str = "",
) -> dict[str, Any]:
    """Attach or update translated captions on the timeline preserving timing."""
    from vidcraft.app.transactions import commit_ops
    from vidcraft.storage.store import load_project

    try:
        project = load_project(s, project_id)
        plan = compile_caption_translation(
            project, translated_cues,
            source_track_id=source_track_id, target_track_id=target_track_id,
            lang=lang, style_id=style_id, mode=mode, preserve_timing=preserve_timing,
        )
        result = commit_ops(s, project_id, plan["ops"], base_revision=base_revision,
                            request_id=request_id, dry_run=dry_run,
                            next_actions=["video_preview", "video_caption"])
        data = dict(result["data"])
        data.update({
            "ops": plan["ops"] if dry_run else [
                {"op": op.get("op"), "clip_id": op.get("clip_id")} for op in plan["ops"]
            ],
            "mapping": plan["mapping"], "lang": lang,
            "timing_preserved_count": sum(1 for m in plan["mapping"] if m["timing_preserved"]),
        })
        return {**result, "data": data}
    except DomainError as exc:
        return exc.envelope()


def attach_translated_transcript(
    s: Settings,
    project_id: str,
    asset_id: str,
    translated_cues: list[dict[str, Any]],
    lang: str,
    *,
    preserve_timing: bool = True,
    label: str = "",
) -> dict[str, Any]:
    """Thin service wrapper over media.transcripts.translated attach."""
    from vidcraft.media import transcripts as _tr

    try:
        return {
            "ok": True,
            "data": _tr.attach_translated_transcript(
                s, project_id, asset_id, translated_cues, lang,
                preserve_timing=preserve_timing, label=label,
            ),
        }
    except DomainError as exc:
        return exc.envelope()


__all__ = [
    "TranscriptTimelineMapper",
    "TimelineSpan",
    "attach_translated_transcript",
    "build_enhanced_silence_ranges",
    "compile_caption_translation",
    "compile_cut_ops",
    "compile_delete_by_transcript",
    "compile_trim_sentence",
    "delete_by_transcript",
    "detect_breath_windows",
    "detect_cleanup_candidates",
    "detect_fillers",
    "detect_repeated_sentences",
    "enhance_silence_ranges",
    "enhanced_silence_cleanup",
    "map_transcript_interval",
    "source_ms_to_timeline_frame",
    "timeline_frame_to_source_ms",
    "translate_captions",
    "trim_sentence",
]

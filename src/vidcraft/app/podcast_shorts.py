"""P07 Podcast-to-Shorts + smooth auto reframe (offline, deterministic).

Pipeline:
1. Long-form transcript (attached or resumable chunked STT via stt_chunks) ->
   sentence segmentation -> topic boundaries.
2. Candidate highlight extraction with transparent structural/hook signals,
   sentence-boundary snapping, overlap/duplicate suppression, and a readable
   rationale. Scores are signals, never a "guaranteed viral" claim.
3. Smooth auto-reframe keyframes using optional YOLO tracks / speaker activity,
   classical camera tracking or center-weighted fallback, lost-subject hold,
   scene-change reset, split-screen fallback metadata, and manual override.
4. Non-destructive child variant projects per short (source link-ingested,
   never mutating the original project) with automatic Unicode VI/EN captions
   and editable standard motion_add keyframes.
5. Resumable batch preview/export orchestration built on storage/jobs.py with
   atomic artifact publication and no partial "done" states.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
import uuid
from fractions import Fraction
from pathlib import Path
from typing import Any

from vidcraft.domain.errors import DomainError, err
from vidcraft.settings import Settings
from vidcraft.storage.store import load_project, write_json

# ---------------------------------------------------------------------------
# Sentence + topic segmentation
# ---------------------------------------------------------------------------

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?…。！？])\s+")
_HOOK_OPENERS_EN = (
    "how", "why", "what", "when", "secret", "biggest", "never", "stop",
    "avoid", "mistake", "mistakes", "here", "this", "you", "did", "does",
    "best", "worst", "should", "must", "nobody", "everyone", "truth",
)
_HOOK_OPENERS_VI = (
    "cách", "tại sao", "vì sao", "bí quyết", "bí mật", "đừng", "tránh",
    "sai lầm", "lớn nhất", "tốt nhất", "bạn", "hãy", "nên", "không",
    "chưa bao giờ", "sự thật", "điều", "mẹo", "hướng dẫn",
)
_STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "so", "of", "to", "in", "on",
    "for", "with", "is", "are", "was", "were", "be", "been", "it", "this",
    "that", "you", "i", "we", "they", "he", "she", "at", "by", "from", "as",
    "và", "hoặc", "nhưng", "của", "là", "có", "được", "cho", "trong", "một",
    "những", "các", "này", "đó", "thì", "mà", "ở", "tới", "với", "bạn",
    "chúng", "tôi", "anh", "em", "rất", "sẽ", "đã", "đang",
}
_NUMBER_RE = re.compile(r"\b\d+(?:[.,]\d+)?%?\b")


def _norm_text(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or "")).casefold()


def _tokens(text: str) -> list[str]:
    cleaned = "".join(ch if (unicodedata.category(ch)[0] in "LNM") else " "
                      for ch in _norm_text(text))
    return [t for t in cleaned.split() if t]


def _content_tokens(text: str) -> list[str]:
    return [t for t in _tokens(text) if len(t) > 1 and t not in _STOPWORDS]


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def extract_sentences(cues: list[dict], *, lang: str = "") -> list[dict[str, Any]]:
    """Split transcript cues into sentence units with ms timing."""
    out: list[dict[str, Any]] = []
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
            out.append({
                "index": len(out), "start_ms": cs, "end_ms": ce,
                "text": text, "lang": str(cue.get("lang") or lang or "und"),
                "cue_index": cue_idx, "cue_indices": [cue_idx],
            })
            continue
        total = max(1, sum(len(p) for p in parts))
        cursor = 0.0
        for part in parts:
            frac_a = cursor / total
            cursor += len(part)
            frac_b = cursor / total
            out.append({
                "index": len(out),
                "start_ms": cs + (ce - cs) * frac_a,
                "end_ms": cs + (ce - cs) * frac_b,
                "text": part,
                "lang": str(cue.get("lang") or lang or "und"),
                "cue_index": cue_idx, "cue_indices": [cue_idx],
            })
    for idx, item in enumerate(out):
        item["index"] = idx
    return out


def snap_to_sentence_boundary(
    sentences: list[dict],
    start_ms: float,
    end_ms: float,
    *,
    min_duration_ms: float = 0.0,
    max_duration_ms: float = 60000.0,
) -> dict[str, Any]:
    """Clamp a window to complete sentence boundaries (never mid-sentence)."""
    if not sentences:
        raise err("SCHEMA", "No sentences to snap candidate window")
    if end_ms <= start_ms:
        raise err("SCHEMA", "Candidate window needs start_ms < end_ms")
    ordered = sorted(sentences, key=lambda s: (float(s["start_ms"]), float(s["end_ms"])))
    n = len(ordered)
    # Start includes the sentence containing/after start_ms (snap backward).
    s0 = 0
    for i, sent in enumerate(ordered):
        if float(sent["end_ms"]) > start_ms:
            s0 = i
            break
    else:
        s0 = n - 1
    # End includes the sentence containing/after end_ms (snap forward).
    s1 = n - 1
    for i in range(s0, n):
        if float(ordered[i]["end_ms"]) >= end_ms:
            s1 = i
            break
    if s1 < s0:
        s1 = s0
    # Clamp maximum duration by dropping trailing whole sentences.
    while s1 > s0 and (float(ordered[s1]["end_ms"]) - float(ordered[s0]["start_ms"])) > max_duration_ms:
        s1 -= 1
    snapped_start = float(ordered[s0]["start_ms"])
    snapped_end = float(ordered[s1]["end_ms"])
    # If still shorter than min, grow whole sentences while within max.
    while snapped_end - snapped_start < min_duration_ms:
        grew = False
        if s1 + 1 < n and (float(ordered[s1 + 1]["end_ms"]) - snapped_start) <= max_duration_ms:
            s1 += 1
            snapped_end = float(ordered[s1]["end_ms"])
            grew = True
        elif s0 > 0 and (snapped_end - float(ordered[s0 - 1]["start_ms"])) <= max_duration_ms:
            s0 -= 1
            snapped_start = float(ordered[s0]["start_ms"])
            grew = True
        if not grew:
            break
    # Re-enforce max after growth.
    while s1 > s0 and (snapped_end - snapped_start) > max_duration_ms:
        s1 -= 1
        snapped_end = float(ordered[s1]["end_ms"])
    if snapped_end - snapped_start < min_duration_ms:
        # Single/few sentences shorter than minimum: extend across remaining
        # sentences up to max if possible; otherwise return honest duration.
        while s1 + 1 < n and (float(ordered[s1 + 1]["end_ms"]) - snapped_start) <= max_duration_ms:
            s1 += 1
            snapped_end = float(ordered[s1]["end_ms"])
            if snapped_end - snapped_start >= min_duration_ms:
                break
    text = " ".join(str(ordered[i]["text"]) for i in range(s0, s1 + 1)).strip()
    return {
        "start_ms": round(snapped_start, 3),
        "end_ms": round(snapped_end, 3),
        "duration_ms": round(snapped_end - snapped_start, 3),
        "start_sentence": s0,
        "end_sentence": s1,
        "sentence_indices": list(range(s0, s1 + 1)),
        "text": text,
        "sentence_bounded": True,
        "original_start_ms": round(float(start_ms), 3),
        "original_end_ms": round(float(end_ms), 3),
    }


def segment_topics(
    sentences: list[dict],
    *,
    pause_ms: float = 700.0,
    overlap_threshold: float = 0.06,
    max_sentences_per_topic: int = 12,
) -> list[dict[str, Any]]:
    """Deterministic topic segmentation along pauses/lexical shifts/lang."""
    ordered = sorted(sentences, key=lambda s: (float(s["start_ms"]), float(s["end_ms"])))
    if not ordered:
        return []
    topics: list[dict[str, Any]] = []
    current: list[dict] = []
    current_tokens: set[str] = set()

    def _flush() -> None:
        nonlocal current, current_tokens
        if not current:
            return
        text = " ".join(str(s["text"]) for s in current).strip()
        toks = _content_tokens(text)
        freq: dict[str, int] = {}
        for tok in toks:
            freq[tok] = freq.get(tok, 0) + 1
        keywords = [k for k, _v in sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))[:8]]
        topics.append({
            "index": len(topics),
            "start_ms": float(current[0]["start_ms"]),
            "end_ms": float(current[-1]["end_ms"]),
            "sentence_indices": [int(s["index"]) for s in current],
            "text": text,
            "keywords": keywords,
            "languages": sorted({str(s.get("lang", "und")) for s in current}),
        })
        current = []
        current_tokens = set()

    prev: dict | None = None
    for sent in ordered:
        sent_tokens = set(_content_tokens(str(sent["text"])))
        gap = 0.0 if prev is None else max(0.0, float(sent["start_ms"]) - float(prev["end_ms"]))
        lang_change = prev is not None and str(prev.get("lang", "und")) != str(sent.get("lang", "und"))
        lexical_shift = (
            prev is not None and len(current) >= 2 and current_tokens and sent_tokens
            and _jaccard(current_tokens, sent_tokens) < overlap_threshold
        )
        if current and (
            gap >= pause_ms or lang_change or lexical_shift
            or len(current) >= max_sentences_per_topic
        ):
            _flush()
            current_tokens = set()
        current.append(sent)
        current_tokens |= sent_tokens
        prev = sent
    _flush()
    return topics


def _hook_signal(text: str, lang: str = "") -> dict[str, Any]:
    first_sentence = _SENTENCE_SPLIT.split(str(text).strip(), maxsplit=1)[0].strip()
    norm = _norm_text(first_sentence)
    tokens = _tokens(norm)
    is_question = "?" in first_sentence or first_sentence.endswith(("？",))
    has_number = bool(_NUMBER_RE.search(first_sentence))
    direct_address = any(t in {"you", "your", "bạn", "các bạn"} for t in tokens)
    opener_hit = ""
    for phrase in _HOOK_OPENERS_VI + _HOOK_OPENERS_EN:
        if norm.startswith(phrase + " ") or norm == phrase or (
            " " + phrase + " " in " " + norm + " " and phrase in {"tại sao", "vì sao"}
        ):
            opener_hit = phrase
            break
    if is_question:
        style = "question"
    elif has_number:
        style = "number"
    elif direct_address:
        style = "direct_address"
    elif opener_hit:
        style = "opener_phrase"
    else:
        style = "statement"
    score = 0.0
    if is_question:
        score += 0.45
    if has_number:
        score += 0.2
    if direct_address:
        score += 0.15
    if opener_hit:
        score += 0.3
    if "!" in first_sentence or "！" in first_sentence:
        score += 0.1
    return {
        "text": first_sentence[:160],
        "style": style,
        "is_question": is_question,
        "has_number": has_number,
        "direct_address": direct_address,
        "opener": opener_hit,
        "signal": round(min(1.0, score), 4),
        "start_ms": None,
        "end_ms": None,
    }


def score_candidate(
    sentences: list[dict],
    start_idx: int,
    end_idx: int,
    *,
    target_duration_ms: float = 30000.0,
    min_duration_ms: float = 8000.0,
    max_duration_ms: float = 60000.0,
) -> dict[str, Any]:
    """Transparent structural/hook scoring for one sentence-bounded window."""
    if not sentences or start_idx < 0 or end_idx >= len(sentences) or end_idx < start_idx:
        raise err("SCHEMA", "Candidate sentence range is invalid")
    block = sentences[start_idx:end_idx + 1]
    start_ms = float(block[0]["start_ms"])
    end_ms = float(block[-1]["end_ms"])
    duration_ms = max(1.0, end_ms - start_ms)
    text = " ".join(str(s["text"]) for s in block).strip()
    tokens = _tokens(text)
    content = _content_tokens(text)
    words_per_sec = len(tokens) / max(1.0, duration_ms / 1000.0)
    hook = _hook_signal(text)
    hook["start_ms"] = round(start_ms, 3)
    hook["end_ms"] = round(float(block[0]["end_ms"]), 3)
    number_count = len(_NUMBER_RE.findall(text))
    question_count = sum(1 for s in block if "?" in str(s["text"]) or "？" in str(s["text"]))
    keyword_unique = len(set(content)) / max(1, len(content))
    ends_complete = bool(re.search(r"[.!?…。！？][\"'”’)\]]*$", text.strip()))
    starts_complete = bool(block[0]["text"].strip())
    duration_fit = max(0.0, 1.0 - abs(duration_ms - target_duration_ms) / max(target_duration_ms, 1.0))
    density_fit = max(0.0, 1.0 - abs(words_per_sec - 2.5) / 3.0)
    completeness = (0.6 if ends_complete else 0.0) + (0.4 if starts_complete else 0.0)
    signals = {
        "duration_fit": round(min(1.0, duration_fit), 4),
        "hook_signal": round(hook["signal"], 4),
        "question_count": question_count,
        "number_count": number_count,
        "direct_address": bool(hook["direct_address"]),
        "opener_phrase": hook["opener"] or "",
        "sentence_bounded": True,
        "completeness": round(completeness, 4),
        "lexical_diversity": round(min(1.0, keyword_unique), 4),
        "speech_density_fit": round(min(1.0, density_fit), 4),
        "word_count": len(tokens),
        "words_per_second": round(words_per_sec, 3),
    }
    score = (
        0.30 * hook["signal"]
        + 0.25 * duration_fit
        + 0.20 * completeness
        + 0.15 * density_fit
        + 0.10 * min(1.0, keyword_unique)
    )
    score = round(max(0.0, min(1.0, score)), 4)
    reasons = []
    if hook["is_question"]:
        reasons.append("opens with a question")
    if hook["has_number"]:
        reasons.append("opens with a concrete number")
    if hook["direct_address"]:
        reasons.append("addresses the viewer directly")
    if hook["opener"]:
        reasons.append(f"hook opener '{hook['opener']}'")
    if ends_complete:
        reasons.append("closes on a complete sentence")
    reasons.append(f"{duration_ms / 1000:.1f}s fits the short window")
    reasons.append(f"{len(tokens)} words at {words_per_sec:.1f}/s")
    reason = "; ".join(reasons)
    return {
        "start_ms": round(start_ms, 3),
        "end_ms": round(end_ms, 3),
        "duration_ms": round(duration_ms, 3),
        "start_sentence": start_idx,
        "end_sentence": end_idx,
        "sentence_indices": list(range(start_idx, end_idx + 1)),
        "text": text,
        "score": score,
        "score_kind": "structural_hook_signal",
        "viral_guarantee": False,
        "signals": signals,
        "hook": hook,
        "reason": reason,
        "requires_review": True,
    }


def _candidate_windows(
    sentences: list[dict],
    topics: list[dict],
    *,
    target_duration_ms: float,
    min_duration_ms: float,
    max_duration_ms: float,
) -> list[tuple[int, int, int]]:
    windows: set[tuple[int, int, int]] = set()
    sent_by_idx = {int(s["index"]): i for i, s in enumerate(sentences)}
    for topic in topics:
        idxs = [sent_by_idx[i] for i in topic["sentence_indices"] if i in sent_by_idx]
        if not idxs:
            continue
        t_start = float(sentences[idxs[0]]["start_ms"])
        t_end = float(sentences[idxs[-1]]["end_ms"])
        if min_duration_ms <= t_end - t_start <= max_duration_ms:
            windows.add((idxs[0], idxs[-1], int(topic["index"])))
        for pos in range(len(idxs)):
            si_idx = idxs[pos]
            # Grow from each sentence to target duration.
            for sj_pos in range(pos, len(idxs)):
                sj_idx = idxs[sj_pos]
                dur = float(sentences[sj_idx]["end_ms"]) - float(sentences[si_idx]["start_ms"])
                if dur >= min_duration_ms:
                    if dur <= max_duration_ms:
                        windows.add((si_idx, sj_idx, int(topic["index"])))
                    break
            # Also a target-closest window anchored at each sentence.
            best_pos = pos
            best_delta = math.inf
            for sj_pos in range(pos, len(idxs)):
                sj_idx = idxs[sj_pos]
                dur = float(sentences[sj_idx]["end_ms"]) - float(sentences[si_idx]["start_ms"])
                if dur > max_duration_ms:
                    break
                delta = abs(dur - target_duration_ms)
                if dur >= min_duration_ms and delta < best_delta:
                    best_delta = delta
                    best_pos = sj_pos
            dur = float(sentences[idxs[best_pos]]["end_ms"]) - float(sentences[si_idx]["start_ms"])
            if min_duration_ms <= dur <= max_duration_ms:
                windows.add((si_idx, idxs[best_pos], int(topic["index"])))
    if len(windows) < 3 and sentences:
        # Fallback sliding windows over all sentences when topics are tiny.
        for si in range(len(sentences)):
            for sj in range(si, len(sentences)):
                dur = float(sentences[sj]["end_ms"]) - float(sentences[si]["start_ms"])
                if dur > max_duration_ms:
                    break
                if dur >= min_duration_ms:
                    windows.add((si, sj, -1))
                    if dur >= target_duration_ms:
                        break
    return sorted(windows)


def extract_short_candidates(
    transcript_or_cues: dict | list[dict],
    *,
    lang: str = "",
    max_candidates: int = 5,
    target_duration_ms: float = 30000.0,
    min_duration_ms: float = 8000.0,
    max_duration_ms: float = 60000.0,
    overlap_ratio: float = 0.2,
    duplicate_jaccard: float = 0.75,
    pause_ms: float = 700.0,
) -> dict[str, Any]:
    """Segment a long transcript into ranked, non-overlapping short candidates."""
    if isinstance(transcript_or_cues, dict):
        cues = list(transcript_or_cues.get("cues") or [])
        lang = lang or str(transcript_or_cues.get("lang") or "")
    else:
        cues = list(transcript_or_cues or [])
    sentences = extract_sentences(cues, lang=lang)
    if not sentences:
        raise err("SCHEMA", "Transcript has no timed cues to segment")
    topics = segment_topics(sentences, pause_ms=pause_ms)
    raw_windows = _candidate_windows(
        sentences, topics,
        target_duration_ms=target_duration_ms,
        min_duration_ms=min_duration_ms,
        max_duration_ms=max_duration_ms,
    )
    topic_by_index = {int(t["index"]): t for t in topics}
    candidates: list[dict[str, Any]] = []
    for s0, s1, tidx in raw_windows:
        scored = score_candidate(
            sentences, s0, s1,
            target_duration_ms=target_duration_ms,
            min_duration_ms=min_duration_ms,
            max_duration_ms=max_duration_ms,
        )
        scored["topic_index"] = tidx
        scored["topic_keywords"] = (
            topic_by_index.get(tidx, {}).get("keywords", []) if tidx >= 0 else []
        )
        scored["languages"] = sorted({
            str(s.get("lang", "und")) for s in sentences[s0:s1 + 1]
        })
        candidates.append(scored)
    if not candidates:
        raise err("SCHEMA", "No candidate short windows fit the requested duration bounds",
                  details={"sentences": len(sentences),
                           "min_duration_ms": min_duration_ms,
                           "max_duration_ms": max_duration_ms})
    candidates.sort(key=lambda c: (-float(c["score"]), float(c["start_ms"])))
    selected: list[dict[str, Any]] = []
    suppressed: list[dict[str, Any]] = []

    def _norm_candidate(text: str) -> set[str]:
        return set(_tokens(text))

    for cand in candidates:
        c0, c1 = float(cand["start_ms"]), float(cand["end_ms"])
        c_tokens = _norm_candidate(cand["text"])
        reason = ""
        for chosen in selected:
            a0, a1 = float(chosen["start_ms"]), float(chosen["end_ms"])
            overlap = max(0.0, min(c1, a1) - max(c0, a0))
            min_dur = max(1.0, min(c1 - c0, a1 - a0))
            if overlap / min_dur > overlap_ratio:
                reason = (f"overlaps selected candidate by "
                          f"{overlap / min_dur:.0%} (> {overlap_ratio:.0%})")
                break
            if _jaccard(c_tokens, _norm_candidate(chosen["text"])) >= duplicate_jaccard:
                reason = "near-duplicate transcript content of an earlier candidate"
                break
            if abs(float(chosen["start_ms"]) - c0) < 500 and abs(float(chosen["end_ms"]) - c1) < 500:
                reason = "same time window as an earlier candidate"
                break
        if reason:
            suppressed.append({**cand, "suppressed_reason": reason})
            continue
        selected.append(cand)
        if len(selected) >= max(1, int(max_candidates)):
            break
    for rank, cand in enumerate(sorted(selected, key=lambda c: float(c["start_ms"])), start=1):
        cand["rank"] = rank
        cand["candidate_id"] = f"short_{rank:02d}"
    return {
        "candidates": sorted(selected, key=lambda c: float(c["start_ms"])),
        "suppressed": suppressed,
        "topics": topics,
        "sentences": sentences,
        "sentence_count": len(sentences),
        "total_cues": len(cues),
        "max_candidates": max_candidates,
        "note": ("candidate scores are transparent structural/hook signals, not a "
                 "guarantee of virality; review every cut before export"),
    }


# ---------------------------------------------------------------------------
# Smooth auto-reframe
# ---------------------------------------------------------------------------


def _sanitize_box(box: Any) -> list[float] | None:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    try:
        x, y, w, h = (float(v) for v in box)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (x, y, w, h)):
        return None
    w = max(0.001, min(1.0, w))
    h = max(0.001, min(1.0, h))
    x = max(0.0, min(1.0 - w, x))
    y = max(0.0, min(1.0 - h, y))
    return [x, y, w, h]


def _smooth_series(values: list[float], window: int) -> list[float]:
    n = len(values)
    if n <= 2 or window <= 1:
        return list(values)
    win = min(window if window % 2 == 1 else window + 1, n if n % 2 == 1 else n - 1)
    win = max(3, win)
    pad = win // 2
    out: list[float] = []
    for i in range(n):
        # Edge-replicate the missing side so endpoints stay smooth.
        samples = [values[min(max(j, 0), n - 1)] for j in range(i - pad, i + pad + 1)]
        out.append(sum(samples) / len(samples) if samples else values[i])
    return out


def _normalize_track_boxes(tracks: list[dict]) -> dict[str, list[tuple[float, list[float], float]]]:
    out: dict[str, list[tuple[float, list[float], float]]] = {}
    for i, track in enumerate(tracks or []):
        if not isinstance(track, dict):
            continue
        tid = str(track.get("id") or track.get("track_id") or f"trk_{i}")
        rows: list[tuple[float, list[float], float]] = []
        for entry in track.get("boxes", []) or []:
            if not isinstance(entry, dict):
                continue
            box = _sanitize_box(entry.get("box"))
            try:
                t = float(entry.get("t", 0.0))
                conf = float(entry.get("conf", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if box is not None and math.isfinite(t):
                rows.append((t, box, conf))
        rows.sort(key=lambda r: r[0])
        if rows:
            out[tid] = rows
    return out


def _boxes_from_frames(frames: list[dict]) -> list[dict]:
    normalized: list[dict] = []
    for frame in frames or []:
        if not isinstance(frame, dict):
            continue
        try:
            t = float(frame.get("t", 0.0))
        except (TypeError, ValueError):
            continue
        dets = []
        for det in frame.get("dets", frame.get("boxes", [])) or []:
            if not isinstance(det, dict):
                continue
            box = _sanitize_box(det.get("box"))
            if box is None:
                continue
            dets.append({
                "cls": str(det.get("cls", det.get("class", "person"))),
                "conf": float(det.get("conf", 0.0) or 0.0),
                "box": box,
            })
        if dets:
            normalized.append({"t": t, "dets": dets})
    return normalized


def _box_at_time(rows: list[tuple[float, list[float], float]], t: float,
                 max_gap: float) -> tuple[list[float], float] | None:
    if not rows:
        return None
    nearest = min(rows, key=lambda r: abs(r[0] - t))
    if abs(nearest[0] - t) > max_gap:
        return None
    return nearest[1], nearest[2]


def _crop_geometry(canvas_width: int, canvas_height: int,
                   source_width: float | None,
                   source_height: float | None) -> dict[str, float]:
    sw = float(source_width or canvas_width)
    sh = float(source_height or canvas_height)
    if sw <= 0 or sh <= 0:
        sw, sh = float(canvas_width), float(canvas_height)
    W, H = float(canvas_width), float(canvas_height)
    scale = max(W / sw, H / sh)
    in_w, in_h = sw * scale, sh * scale
    return {
        "in_w": in_w, "in_h": in_h,
        "pan_x": max(0.0, in_w - W), "pan_y": max(0.0, in_h - H),
    }


def _offset_for_center(cx: float, cy: float, geom: dict[str, float]) -> tuple[float, float]:
    dx = (cx - 0.5) * geom["in_w"]
    dy = (cy - 0.5) * geom["in_h"]
    lim_x = geom["pan_x"] / 2.0
    lim_y = geom["pan_y"] / 2.0
    return max(-lim_x, min(lim_x, dx)), max(-lim_y, min(lim_y, dy))


def _clamp_offset(dx: float, dy: float, geom: dict[str, float]) -> tuple[float, float]:
    lim_x = geom["pan_x"] / 2.0
    lim_y = geom["pan_y"] / 2.0
    return max(-lim_x, min(lim_x, dx)), max(-lim_y, min(lim_y, dy))


def _manual_keys(
    manual: Any,
    duration_frames: int,
    geom: dict[str, float],
) -> tuple[list[dict], list[dict]]:
    last = max(0, int(duration_frames) - 1)

    def _mk_keys(raw: list[dict], axis: str) -> list[dict]:
        clean: list[dict] = []
        for k in raw:
            if not isinstance(k, dict):
                continue
            try:
                fr = max(0, min(last, int(k.get("frame", 0))))
                val = float(k.get(axis, k.get("value", 0.0)))
            except (TypeError, ValueError):
                continue
            clean.append({"frame": fr, "value": round(val, 3),
                          "interp": str(k.get("interp", "smooth"))})
        clean.sort(key=lambda k: k["frame"])
        # Deduplicate frames, keep last.
        by_frame = {k["frame"]: k for k in clean}
        out = [by_frame[f] for f in sorted(by_frame)]
        if not out:
            out = [{"frame": 0, "value": 0.0, "interp": "smooth"}]
        if out[0]["frame"] != 0:
            out.insert(0, {"frame": 0, "value": out[0]["value"], "interp": "smooth"})
        if last > 0 and out[-1]["frame"] != last:
            out.append({"frame": last, "value": out[-1]["value"], "interp": "smooth"})
        return out

    if isinstance(manual, dict):
        if "x_keys" in manual or "y_keys" in manual:
            x_keys = _mk_keys(list(manual.get("x_keys") or []), "value")
            y_keys = _mk_keys(list(manual.get("y_keys") or []), "value")
        elif "keyframes" in manual and isinstance(manual["keyframes"], list):
            x_keys = _mk_keys(list(manual["keyframes"]), "x")
            y_keys = _mk_keys(list(manual["keyframes"]), "y")
        else:
            try:
                dx = float(manual.get("x", 0.0))
                dy = float(manual.get("y", 0.0))
            except (TypeError, ValueError):
                dx = dy = 0.0
            dx, dy = _clamp_offset(dx, dy, geom)
            x_keys = [{"frame": 0, "value": round(dx, 3), "interp": "smooth"}]
            y_keys = [{"frame": 0, "value": round(dy, 3), "interp": "smooth"}]
            if last > 0:
                x_keys.append({"frame": last, "value": round(dx, 3), "interp": "smooth"})
                y_keys.append({"frame": last, "value": round(dy, 3), "interp": "smooth"})
        # Clamp values to crop pan range while keeping editability.
        for key in x_keys + y_keys:
            key["value"] = round(float(key["value"]), 3)
        return x_keys, y_keys
    if isinstance(manual, list):
        x_keys = _mk_keys([k for k in manual if isinstance(k, dict)], "x")
        y_keys = _mk_keys([k for k in manual if isinstance(k, dict)], "y")
        return x_keys, y_keys
    return ([{"frame": 0, "value": 0.0, "interp": "smooth"}],
            [{"frame": 0, "value": 0.0, "interp": "smooth"}])


def generate_reframe_keyframes(
    *,
    clip_id: str,
    duration_frames: int,
    canvas_width: int = 1080,
    canvas_height: int = 1920,
    source_width: float | None = None,
    source_height: float | None = None,
    fps_num: int = 30,
    fps_den: int = 1,
    tracks: list[dict] | None = None,
    frames: list[dict] | None = None,
    speaker_activity: list[dict] | None = None,
    scene_cuts_sec: list[float] | None = None,
    manual_override: Any = None,
    classical_tracking: dict | None = None,
    subject_center: tuple[float, float] = (0.5, 0.45),
    smoothing_window: int = 5,
    lost_subject_hold_frames: int = 12,
    lost_subject_frames: int = 45,
    allow_split_screen: bool = True,
    include_transform_fill: bool = False,
    sample_interval_frames: int | None = None,
) -> dict[str, Any]:
    """Generate smooth, editable standard motion_add x/y reframe keyframes."""
    duration = max(1, int(duration_frames))
    fps = Fraction(int(fps_num), max(int(fps_den), 1))
    geom = _crop_geometry(int(canvas_width), int(canvas_height),
                          source_width, source_height)
    last_frame = max(0, duration - 1)
    interp = "smooth"

    def _emit(x_keys: list[dict], y_keys: list[dict], strategy: str,
              extra: dict[str, Any] | None = None) -> dict[str, Any]:
        ops: list[dict[str, Any]] = []
        if include_transform_fill:
            ops.append({"op": "set_transform", "clip_id": clip_id,
                        "transform": {"mode": "fill"}})
        ops.append({"op": "motion_add", "clip_id": clip_id, "property": "x",
                    "keyframes": x_keys, "mode": "replace"})
        ops.append({"op": "motion_add", "clip_id": clip_id, "property": "y",
                    "keyframes": y_keys, "mode": "replace"})
        out: dict[str, Any] = {
            "clip_id": clip_id,
            "strategy": strategy,
            "mode": "single",
            "x_keys": x_keys,
            "y_keys": y_keys,
            "ops": ops,
            "crop_geometry": {k: round(v, 3) for k, v in geom.items()},
            "manual_override_applied": strategy == "manual_override",
            "requires_review": True,
            "note": ("editable standard motion_add x/y keyframes (canvas-pixel "
                     "crop offsets from centered fill); review in preview"),
        }
        if extra:
            out.update(extra)
        return out

    if manual_override is not None:
        xk, yk = _manual_keys(manual_override, duration, geom)
        return _emit(xk, yk, "manual_override", {
            "smoothing": {"window": 0, "applied": False},
            "lost_subject": {"lost_samples": 0, "method": "manual_override"},
            "scene_changes": [],
            "split_screen": {"enabled": False},
        })

    track_map = _normalize_track_boxes(tracks or [])
    if not track_map and frames:
        normalized = _boxes_from_frames(frames)
        if normalized:
            from vidcraft.media import detect as _detect

            associated = _detect.associate(normalized)
            track_map = _normalize_track_boxes(associated)

    # No visual tracks: try classical camera tracking or center fallback.
    if not track_map and classical_tracking:
        raw_x = list(classical_tracking.get("x_keys") or [])
        raw_y = list(classical_tracking.get("y_keys") or [])
        if raw_x or raw_y:
            xk = _manual_keys({"x_keys": raw_x}, duration, geom)[0]
            yk = _manual_keys({"y_keys": raw_y}, duration, geom)[1]
            for key in xk + yk:
                key["interp"] = interp
            return _emit(xk, yk, "classical_tracking", {
                "smoothing": {"window": smoothing_window, "applied": True},
                "lost_subject": {"lost_samples": 0, "method": "classical_camera"},
                "scene_changes": [],
                "split_screen": {"enabled": False},
            })

    # Sample output frames at a bounded interval.
    if sample_interval_frames is None:
        step = max(1, int(round(float(fps) * 0.5)))
    else:
        step = max(1, int(sample_interval_frames))
    sample_frames = list(range(0, duration, step))
    if sample_frames[-1] != last_frame:
        sample_frames.append(last_frame)
    scene_cuts = sorted(float(c) for c in (scene_cuts_sec or []))

    if not track_map:
        cx, cy = subject_center
        dx, dy = _clamp_offset(*_offset_for_center(cx, cy, geom), geom)
        xk = [{"frame": 0, "value": round(dx, 3), "interp": interp}]
        yk = [{"frame": 0, "value": round(dy, 3), "interp": interp}]
        if last_frame > 0:
            xk.append({"frame": last_frame, "value": round(dx, 3), "interp": interp})
            yk.append({"frame": last_frame, "value": round(dy, 3), "interp": interp})
        return _emit(xk, yk, "center_weighted_fallback", {
            "smoothing": {"window": smoothing_window, "applied": True},
            "lost_subject": {"lost_samples": 0, "method": "center_weighted"},
            "scene_changes": [],
            "split_screen": {"enabled": False},
            "fallback_reason": "no detector or tracking data available",
        })

    # Pick primary track by persistence * confidence (deterministic).
    def _track_score(tid: str) -> tuple[float, int, str]:
        rows = track_map[tid]
        mean_conf = sum(r[2] for r in rows) / max(1, len(rows))
        return (len(rows) * mean_conf, len(rows), tid)

    track_ids = sorted(track_map, key=_track_score, reverse=True)
    primary_id = track_ids[0]

    # Multi-speaker split-screen fallback when simultaneous speakers exist and
    # no explicit active-speaker signal resolves them.
    split_screen: dict[str, Any] = {"enabled": False}
    if allow_split_screen and len(track_ids) >= 2 and not speaker_activity:
        top = track_map[track_ids[0]]
        second = track_map[track_ids[1]]
        tset_a = {round(t, 2) for t, _b, _c in top}
        tset_b = {round(t, 2) for t, _b, _c in second}
        common = tset_a & tset_b
        if common:
            mean_cx_a = sum(b[0] + b[2] / 2 for _t, b, _c in top) / len(top)
            mean_cx_b = sum(b[0] + b[2] / 2 for _t, b, _c in second) / len(second)
            if abs(mean_cx_a - mean_cx_b) >= 0.15:
                left_id, left_cx, right_id, right_cx = (
                    (track_ids[0], mean_cx_a, track_ids[1], mean_cx_b)
                    if mean_cx_a <= mean_cx_b else
                    (track_ids[1], mean_cx_b, track_ids[0], mean_cx_a)
                )
                split_screen = {
                    "enabled": True,
                    "regions": [
                        {"track_id": left_id, "side": "left",
                         "mean_cx": round(left_cx, 4)},
                        {"track_id": right_id, "side": "right",
                         "mean_cx": round(right_cx, 4)},
                    ],
                    "suggested_layouts": ["split_left", "split_right"],
                    "reason": "two speakers are simultaneously visible far apart",
                }

    speaker_ranges = []
    for item in speaker_activity or []:
        if not isinstance(item, dict):
            continue
        try:
            a, b = float(item.get("start_sec", 0.0)), float(item.get("end_sec", 0.0))
        except (TypeError, ValueError):
            continue
        if b > a:
            speaker_ranges.append((a, b, str(item.get("track_id") or item.get("speaker_id") or "")))

    def _active_track_at(t: float) -> str | None:
        for a, b, tid in speaker_ranges:
            if a <= t < b:
                if tid and tid in track_map:
                    return tid
                if not tid and primary_id in track_map:
                    return primary_id
        return primary_id

    raw_dx: list[float] = []
    raw_dy: list[float] = []
    lost_flags: list[bool] = []
    lost_total = 0
    last_offsets: tuple[float, float] | None = None
    last_hit_frame = -1
    scene_changes_seen: list[float] = []
    prev_t = -1.0
    max_gap = max(0.75, 2.0 * step / float(fps))

    for frame in sample_frames:
        t = float(Fraction(frame) / fps)
        for cut in scene_cuts:
            if prev_t < cut <= t + 1e-9:
                scene_changes_seen.append(cut)
                last_offsets = None
                last_hit_frame = -1
        prev_t = t
        tid = _active_track_at(t)
        rows = track_map.get(tid or primary_id)
        hit = _box_at_time(rows, t, max_gap) if rows else None
        if hit is None:
            lost_flags.append(True)
            lost_total += 1
            if last_offsets is None:
                tx, ty = _offset_for_center(*subject_center, geom)
            else:
                hold_sec = lost_subject_hold_frames / float(fps)
                lost_frames = max(0, frame - max(0, last_hit_frame))
                lost_sec = lost_frames / float(fps)
                if lost_sec <= hold_sec:
                    tx, ty = last_offsets
                else:
                    decay_total = max(
                        1.0 / float(fps),
                        lost_subject_frames / float(fps) - hold_sec,
                    )
                    weight = max(0.0, 1.0 - (lost_sec - hold_sec) / decay_total)
                    tx, ty = last_offsets[0] * weight, last_offsets[1] * weight
            tx, ty = _clamp_offset(tx, ty, geom)
            raw_dx.append(tx)
            raw_dy.append(ty)
            continue
        box, _conf = hit
        lost_flags.append(False)
        cx = float(box[0]) + float(box[2]) / 2.0
        cy = float(box[1]) + float(box[3]) / 2.0
        tx, ty = _offset_for_center(cx, cy, geom)
        raw_dx.append(tx)
        raw_dy.append(ty)
        last_offsets = (tx, ty)
        last_hit_frame = frame

    # If every sample was lost, fall back to center-weighted.
    if all(lost_flags):
        strategy = "center_weighted_fallback"
    elif split_screen.get("enabled"):
        strategy = "split_screen"
    elif speaker_activity:
        strategy = "active_speaker"
    else:
        strategy = "yolo_tracks"

    sm_dx = _smooth_series(raw_dx, smoothing_window)
    sm_dy = _smooth_series(raw_dy, smoothing_window)
    xk = [{"frame": sample_frames[i], "value": round(sm_dx[i], 3), "interp": interp}
          for i in range(len(sample_frames))]
    yk = [{"frame": sample_frames[i], "value": round(sm_dy[i], 3), "interp": interp}
          for i in range(len(sample_frames))]
    result = _emit(xk, yk, strategy, {
        "smoothing": {"window": smoothing_window, "applied": smoothing_window > 1,
                      "sample_frames": len(sample_frames)},
        "lost_subject": {
            "lost_samples": lost_total,
            "total_samples": len(sample_frames),
            "method": "hold_then_decay_to_center" if lost_total else "none",
            "hold_frames": lost_subject_hold_frames,
            "decay_frames": lost_subject_frames,
        },
        "scene_changes": scene_changes_seen,
        "split_screen": split_screen,
        "active_speaker": {
            "ranges": len(speaker_ranges),
            "preferred": bool(speaker_activity),
        },
        "primary_track_id": primary_id,
        "tracks": len(track_ids),
    })
    if split_screen.get("enabled"):
        result["mode"] = "split_screen"
    return result


# ---------------------------------------------------------------------------
# Transcript availability + service wrapper for reframe
# ---------------------------------------------------------------------------


def load_transcript_for_shorts(
    s: Settings,
    project_id: str,
    asset_id: str,
    *,
    transcribe: bool = False,
    stt_options: dict[str, Any] | None = None,
    ctx: Any = None,
) -> dict[str, Any]:
    """Return attached transcript cues, optionally resuming chunked STT first."""
    from vidcraft.media import transcripts as _tr

    try:
        view = _tr.load_editable_transcript(s, project_id, asset_id)
        cues = list(view.get("cues") or [])
        if cues:
            return {
                "asset_id": asset_id,
                "cues": cues,
                "lang": view.get("lang", "und"),
                "source": "attached_transcript",
                "resumable": True,
                "raw_sha256": view.get("raw_sha256", ""),
            }
    except DomainError as exc:
        if exc.payload.get("code") != "NOT_FOUND":
            raise
    if not transcribe:
        raise err("NOT_FOUND", "No timed transcript is attached",
                  location={"asset_id": asset_id},
                  suggestions=[{"action": "transcribe with chunked resumable STT"},
                               {"action": "attach a transcript first"}])
    from vidcraft.media import stt as _stt

    kwargs = dict(stt_options or {})
    report = _stt.transcribe(
        s, project_id, asset_id,
        model=kwargs.get("model"),
        language=kwargs.get("language"),
        engine=kwargs.get("engine", "auto"),
        device=kwargs.get("device", "auto"),
        chunked=True,
        ctx=ctx,
    )
    attached = _tr.apply_machine_transcript(s, project_id, asset_id, report)
    view = _tr.load_editable_transcript(s, project_id, asset_id)
    return {
        "asset_id": asset_id,
        "cues": list(view.get("cues") or []),
        "lang": view.get("lang", "und"),
        "source": "chunked_stt",
        "resumable": True,
        "chunks_reused": report.get("chunks_reused", 0),
        "attached": attached,
    }


def reframe_clip_plan(
    s: Settings,
    project_id: str,
    clip_id: str,
    *,
    frames: list[dict] | None = None,
    tracks: list[dict] | None = None,
    speaker_activity: list[dict] | None = None,
    scene_cuts_sec: list[float] | None = None,
    manual_override: Any = None,
    classical_tracking: dict | None = None,
    try_detect: bool = False,
    use_classical: bool = False,
    detect_options: dict[str, Any] | None = None,
    source_size: tuple[int, int] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Compute an auto-reframe plan for a timeline clip with offline fallbacks."""
    from vidcraft.app.assets import get_assets_manifest
    from vidcraft.media import detect as _detect

    project = load_project(s, project_id)
    _track, clip = project.find_clip(clip_id)
    meta = get_assets_manifest(s, project_id).get(clip.asset_id, {})
    sw, sh = source_size if source_size else (
        int(meta.get("width") or 0) or None, int(meta.get("height") or 0) or None
    )
    fallback_reason = ""
    if frames is None and not tracks and not classical_tracking and try_detect:
        try:
            from vidcraft.ai import DetectOptions

            opts = DetectOptions.model_validate(detect_options or {})
            report = _detect.detect_asset(s, project_id, clip.asset_id, opts)
            det_frames = [
                {"t": float(fr.get("t", 0.0)), "dets": fr.get("dets", [])}
                for fr in report.get("detections", [])
            ]
            if det_frames:
                frames = det_frames
        except DomainError as exc:
            fallback_reason = f"detector unavailable: {exc.payload.get('code')}"
        except Exception as exc:  # noqa: BLE001 - optional detector never blocks
            fallback_reason = f"detector unavailable: {type(exc).__name__}"
    if (frames is None and not tracks and not classical_tracking and use_classical
            and clip.asset_id):
        try:
            from vidcraft.media import motion_track as _mt

            report = _mt.track(s, project_id, clip.asset_id, mode="camera",
                               clip_id=clip_id)
            if report.get("quality") == "ok":
                classical_tracking = report.get("follow")
            if not classical_tracking:
                fallback_reason = fallback_reason or "classical tracking low texture"
        except Exception as exc:  # noqa: BLE001 - fallback never blocks
            fallback_reason = fallback_reason or f"classical tracking unavailable: {type(exc).__name__}"
    plan = generate_reframe_keyframes(
        clip_id=clip_id,
        duration_frames=clip.duration_frames,
        canvas_width=project.canvas.width,
        canvas_height=project.canvas.height,
        source_width=sw,
        source_height=sh,
        fps_num=project.timebase.fps_num,
        fps_den=project.timebase.fps_den,
        tracks=tracks,
        frames=frames,
        speaker_activity=speaker_activity,
        scene_cuts_sec=scene_cuts_sec,
        manual_override=manual_override,
        classical_tracking=classical_tracking,
        **kwargs,
    )
    if fallback_reason:
        plan["fallback_reason"] = fallback_reason
    return plan


def apply_reframe(
    s: Settings,
    project_id: str,
    clip_id: str,
    *,
    dry_run: bool = False,
    base_revision: int | None = None,
    request_id: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    """Compile and commit auto-reframe keyframes on a clip."""
    from vidcraft.app.transactions import commit_ops

    try:
        plan = reframe_clip_plan(s, project_id, clip_id, **kwargs)
        result = commit_ops(s, project_id, plan["ops"],
                            base_revision=base_revision,
                            request_id=request_id, dry_run=dry_run,
                            next_actions=["video_preview", "timeline_history"])
        data = dict(result["data"])
        data.update({
            "reframe": {k: v for k, v in plan.items() if k != "ops"},
            "op_count": len(plan["ops"]),
        })
        return {**result, "data": data}
    except DomainError as exc:
        return exc.envelope()


# ---------------------------------------------------------------------------
# Non-destructive child variant projects
# ---------------------------------------------------------------------------


def _ms_to_frames(ms: float, rate: Fraction) -> int:
    val = Fraction(str(float(ms))) * rate / 1000
    return int(round(float(val)))


def _candidate_cues(
    cues: list[dict],
    start_ms: float,
    end_ms: float,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for cue in cues or []:
        if not isinstance(cue, dict):
            continue
        try:
            cs, ce = float(cue["start_ms"]), float(cue["end_ms"])
        except (KeyError, TypeError, ValueError):
            continue
        if ce <= start_ms or cs >= end_ms:
            continue
        a, b = max(cs, start_ms), min(ce, end_ms)
        if b <= a:
            continue
        item: dict[str, Any] = {
            "start_ms": round(a - start_ms, 3),
            "end_ms": round(b - start_ms, 3),
            "text": str(cue.get("text", "")).strip(),
            "lang": str(cue.get("lang") or "und"),
        }
        if cue.get("words"):
            words = []
            for w in cue["words"]:
                if not isinstance(w, dict):
                    continue
                try:
                    ws, we = float(w["start_ms"]), float(w["end_ms"])
                except (KeyError, TypeError, ValueError):
                    continue
                wa, wb = max(ws, start_ms), min(we, end_ms)
                if wb <= wa:
                    continue
                words.append({
                    **w,
                    "start_ms": round(wa - start_ms, 3),
                    "end_ms": round(wb - start_ms, 3),
                })
            if words:
                item["words"] = words
        if item["text"]:
            out.append(item)
    return out


def _caption_lang_tracks(
    cues: list[dict],
    translations: dict[str, list[dict]] | None,
) -> dict[str, list[dict]]:
    """Group candidate-relative cues by language for automatic VI/EN captions."""
    groups: dict[str, list[dict]] = {}
    for cue in cues:
        lang = str(cue.get("lang") or "und")
        groups.setdefault(lang, []).append(cue)
    for lang, items in (translations or {}).items():
        if not items:
            continue
        group = groups.setdefault(str(lang), [])
        for idx, item in enumerate(items):
            if isinstance(item, str):
                if idx < len(cues):
                    group.append({
                        "start_ms": cues[idx]["start_ms"],
                        "end_ms": cues[idx]["end_ms"],
                        "text": item, "lang": str(lang),
                    })
            elif isinstance(item, dict):
                text = str(item.get("text", "")).strip()
                if not text:
                    continue
                entry: dict[str, Any] = {"text": text, "lang": str(lang)}
                if "start_ms" in item and "end_ms" in item:
                    entry["start_ms"] = float(item["start_ms"])
                    entry["end_ms"] = float(item["end_ms"])
                elif idx < len(cues):
                    entry["start_ms"] = cues[idx]["start_ms"]
                    entry["end_ms"] = cues[idx]["end_ms"]
                else:
                    continue
                if item.get("words"):
                    entry["words"] = item["words"]
                group.append(entry)
    return groups


def create_short_variants(
    s: Settings,
    project_id: str,
    candidates: list[dict],
    *,
    transcript_cues: list[dict] | None = None,
    asset_id: str = "",
    target_profile: str = "short_vertical",
    base_name: str = "Short",
    captions: bool = True,
    caption_style: str = "caption.punchy_vi",
    translations: dict[str, list[dict]] | None = None,
    bilingual: bool = True,
    reframe_options: dict[str, Any] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create one non-destructive child project per candidate short."""
    from vidcraft.app.assets import _resolve_asset, get_assets_manifest
    from vidcraft.app.projects import create_project
    from vidcraft.app.transactions import commit_ops
    from vidcraft.storage.store import read_manifest

    original = load_project(s, project_id)
    original_revision = original.revision
    original_manifest = get_assets_manifest(s, project_id)
    original_name = str(read_manifest(s, project_id).get("name", project_id))
    if not candidates:
        raise err("SCHEMA", "No candidates to create variant projects for")
    # Resolve the source video asset: explicit asset_id, else first V1 clip.
    if not asset_id:
        for track in original.tracks:
            if track.type == "video" and track.clips:
                asset_id = track.clips[0].asset_id
                break
    if not asset_id or asset_id not in original_manifest:
        raise err("NOT_FOUND", "No source video asset found for shorts variants",
                  location={"asset_id": asset_id})
    info = original_manifest[asset_id]
    if info.get("kind") not in ("video", "audio"):
        raise err("SCHEMA", "Shorts variants need a video or audio asset",
                  location={"asset_id": asset_id, "kind": info.get("kind")})
    src_path = _resolve_asset(s, project_id, info)
    if not src_path.exists():
        raise err("ASSET_OFFLINE", f"Source asset {asset_id} is offline",
                  location={"asset_id": asset_id})
    if transcript_cues is None:
        from vidcraft.media import transcripts as _tr

        try:
            view = _tr.load_editable_transcript(s, project_id, asset_id)
            transcript_cues = list(view.get("cues") or [])
        except DomainError:
            transcript_cues = []
    variants: list[dict[str, Any]] = []
    for idx, cand in enumerate(candidates, start=1):
        start_ms = float(cand["start_ms"])
        end_ms = float(cand["end_ms"])
        if end_ms <= start_ms:
            raise err("SCHEMA", f"Candidate {idx} has empty range")
        child_ops_preview: list[dict[str, Any]] = []
        rel_cues = _candidate_cues(list(transcript_cues or []), start_ms, end_ms)
        if dry_run:
            variants.append({
                "index": idx, "candidate_id": cand.get("candidate_id", f"short_{idx:02d}"),
                "name": f"{original_name} {base_name} {idx}",
                "start_ms": start_ms, "end_ms": end_ms,
                "captions": len(rel_cues), "dry_run": True,
                "reason": cand.get("reason", ""),
                "hook": cand.get("hook", {}),
            })
            continue
        child_name = f"{original_name} {base_name} {idx}"
        child = create_project(
            s, child_name, profile=target_profile, media_mode="link",
            policy_id=original.policy_id,
        )
        child_id = child.project_id
        # Link-ingest the source into the child (never copy/mutate original).
        from vidcraft.app.assets import ingest_local

        child_asset = ingest_local(s, child_id, src_path, mode="link")["asset_id"]
        child_manifest = get_assets_manifest(s, child_id)
        child_info = child_manifest.get(child_asset, {})
        child_fps = Fraction(
            int(child.timebase.fps_num), max(int(child.timebase.fps_den), 1)
        )
        src_rate = Fraction(
            int(child_info.get("fps_num") or child.timebase.fps_num),
            max(int(child_info.get("fps_den") or child.timebase.fps_den), 1),
        )
        src_in = max(0, _ms_to_frames(start_ms, src_rate))
        end_src = max(src_in + 1, _ms_to_frames(end_ms, src_rate))
        duration_frames = max(1, _ms_to_frames(end_ms - start_ms, child_fps))
        video_clip_id = f"short_v{idx:02d}"
        ops: list[dict[str, Any]] = [{
            "op": "insert_clip", "track_id": "V1", "asset_id": child_asset,
            "clip_id": video_clip_id, "at_frame": 0,
            "duration_frames": duration_frames, "src_in": src_in,
        }]
        if child_info.get("has_audio") or child_info.get("kind") == "audio":
            ops.append({
                "op": "insert_clip", "track_id": "A1", "asset_id": child_asset,
                "clip_id": f"short_a{idx:02d}", "at_frame": 0,
                "duration_frames": duration_frames, "src_in": src_in,
            })
        # Reframe keyframes (editable standard motion_add ops).
        r_opts = dict(reframe_options or {})
        plan = generate_reframe_keyframes(
            clip_id=video_clip_id,
            duration_frames=duration_frames,
            canvas_width=child.canvas.width,
            canvas_height=child.canvas.height,
            source_width=int(child_info.get("width") or 0) or None,
            source_height=int(child_info.get("height") or 0) or None,
            fps_num=child.timebase.fps_num,
            fps_den=child.timebase.fps_den,
            **r_opts,
        )
        ops.extend(plan["ops"])
        caption_ids: list[str] = []
        captions_by_lang: dict[str, int] = {}
        if captions and rel_cues:
            groups = _caption_lang_tracks(rel_cues, translations) if bilingual else {
                str(rel_cues[0].get("lang") or "und"): rel_cues
            }
            track_no = 1
            for lang, group in sorted(groups.items()):
                track_id = f"T{track_no}"
                track_no += 1
                for cap_idx, cue in enumerate(group, start=1):
                    st_fr = max(0, _ms_to_frames(float(cue["start_ms"]), child_fps))
                    en_fr = max(st_fr + 1, _ms_to_frames(float(cue["end_ms"]), child_fps))
                    cid = f"short{idx:02d}_cap{track_no - 1}_{cap_idx:02d}"
                    ops.append({
                        "op": "add_text", "track_id": track_id, "clip_id": cid,
                        "text": cue["text"], "start_frame": min(st_fr, duration_frames - 1),
                        "duration_frames": max(1, min(en_fr, duration_frames) - min(st_fr, duration_frames - 1)),
                        "style_id": caption_style,
                        "lang": str(cue.get("lang") or lang or "und"),
                    })
                    if cue.get("words"):
                        ops.append({"op": "caption_words", "clip_id": cid,
                                    "words": cue["words"], "mode": "replace"})
                    caption_ids.append(cid)
                    captions_by_lang[str(cue.get("lang") or lang or "und")] = (
                        captions_by_lang.get(str(cue.get("lang") or lang or "und"), 0) + 1
                    )
        child_ops_preview = ops
        result = commit_ops(s, child_id, ops, base_revision=child.revision)
        # Persist short metadata in the child only (original stays untouched).
        short_meta = {
            "parent_project_id": project_id,
            "parent_revision": original_revision,
            "candidate": cand,
            "index": idx,
            "source_asset_id": asset_id,
            "child_asset_id": child_asset,
            "source_window": {"start_ms": start_ms, "end_ms": end_ms,
                              "src_in": src_in, "src_end": end_src},
            "duration_frames": duration_frames,
            "video_clip_id": video_clip_id,
            "caption_clip_ids": caption_ids,
            "captions_by_lang": captions_by_lang,
            "reframe": {k: v for k, v in plan.items() if k != "ops"},
        }
        write_json(s.project_dir(child_id) / "meta" / "short.json", short_meta)
        # Verify original unchanged after child creation.
        after = load_project(s, project_id)
        if after.revision != original_revision:
            raise err("CONFLICT", "Original project changed while creating shorts",
                      location={"project_id": project_id})
        variants.append({
            "index": idx,
            "candidate_id": cand.get("candidate_id", f"short_{idx:02d}"),
            "project_id": child_id,
            "name": child_name,
            "profile": target_profile,
            "revision": int(result["revision"]),
            "start_ms": start_ms, "end_ms": end_ms,
            "duration_frames": duration_frames,
            "video_clip_id": video_clip_id,
            "caption_clip_ids": caption_ids,
            "captions_by_lang": captions_by_lang,
            "reframe_strategy": plan["strategy"],
            "reframe_mode": plan["mode"],
            "x_keyframes": len(plan["x_keys"]),
            "y_keyframes": len(plan["y_keys"]),
            "reason": cand.get("reason", ""),
            "hook": cand.get("hook", {}),
            "ops_count": len(child_ops_preview),
        })
    return {
        "original_project_id": project_id,
        "original_revision": original_revision,
        "original_modified": False,
        "variants": variants,
        "count": len(variants),
        "note": "child variant projects are independent editable projects; original untouched",
    }


# ---------------------------------------------------------------------------
# Resumable batch preview / export (storage/jobs.py + atomic artifacts)
# ---------------------------------------------------------------------------


def _batch_state_path(s: Settings, project_id: str, batch_id: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in batch_id)[:80]
    root = s.data_dir.resolve() / "shorts_state" / project_id
    path = root / f"{safe}.json"
    if path.is_symlink() or path.resolve().parent != root.resolve():
        raise err("POLICY", "Shorts batch state escapes the workspace",
                  location={"batch_id": batch_id})
    return path


def load_batch_state(s: Settings, project_id: str, batch_id: str) -> dict[str, Any]:
    path = _batch_state_path(s, project_id, batch_id)
    if not path.exists():
        raise err("NOT_FOUND", f"Shorts batch {batch_id} not found",
                  location={"project_id": project_id, "batch_id": batch_id})
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise err("MEDIA", "Shorts batch state is unreadable",
                  location={"batch_id": batch_id})
    return data


def save_batch_state(s: Settings, project_id: str, state: dict[str, Any]) -> Path:
    batch_id = str(state.get("batch_id") or "")
    path = _batch_state_path(s, project_id, batch_id)
    write_json(path, state)
    return path


def create_batch_state(
    s: Settings,
    project_id: str,
    variants: list[dict],
    *,
    batch_id: str = "",
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a durable batch state file for resumable preview/export."""
    original = load_project(s, project_id)
    bid = batch_id or f"batch_{uuid.uuid4().hex[:10]}"
    items: list[dict[str, Any]] = []
    for i, var in enumerate(variants, start=1):
        pid = str(var.get("project_id") or var.get("variant_project_id") or "")
        if not pid:
            raise err("SCHEMA", f"Variant {i} has no project_id")
        items.append({
            "index": i,
            "variant_project_id": pid,
            "candidate_id": var.get("candidate_id", f"short_{i:02d}"),
            "name": var.get("name", pid),
            "status": "pending",
            "preview_status": "pending",
            "preview_path": "",
            "export_status": "pending",
            "export_path": "",
            "attempts": 0,
            "error": None,
        })
    state: dict[str, Any] = {
        "batch_id": bid,
        "project_id": project_id,
        "original_revision": original.revision,
        "stage": "preview",
        "status": "pending",
        "items": items,
        "options": dict(options or {}),
        "last_job_id": "",
        "updated_at": "",
    }
    save_batch_state(s, project_id, state)
    return state


def next_pending_items(state: dict[str, Any], stage: str) -> list[dict[str, Any]]:
    status_key = f"{stage}_status"
    return [item for item in state.get("items", [])
            if str(item.get(status_key, "pending")) != "completed"]


def _artifact_ok(s: Settings, path: str) -> bool:
    if not path:
        return False
    p = Path(path)
    if not p.is_file() or p.stat().st_size <= 0:
        return False
    try:
        from vidcraft.media import probe as _probe

        info = _probe.probe(s, p)
        return bool(info.get("has_video")) and float(info.get("duration", 0) or 0) > 0
    except Exception:  # noqa: BLE001
        return False


def _render_variant_stage(
    s: Settings,
    project_id: str,
    item: dict[str, Any],
    *,
    stage: str,
    crf: int,
    preset: str,
    ctx: Any,
    render_fn: Any = None,
) -> Path:
    from vidcraft.app.assets import _resolve_asset, get_assets_manifest
    from vidcraft.platforms import replace_file
    from vidcraft.render import ffmpeg_backend
    from vidcraft.render import qa as _qa

    variant_id = str(item["variant_project_id"])
    project = load_project(s, variant_id)
    manifest = get_assets_manifest(s, variant_id)
    paths = {aid: _resolve_asset(s, variant_id, info)
             for aid, info in manifest.items()}
    assets = {aid: p for aid, p in paths.items() if p.is_file()}
    pre = _qa.preflight(project, {k: str(v) for k, v in assets.items()},
                        manifest, s)
    if not pre.get("ok"):
        raise err("PREFLIGHT", "; ".join(pre.get("blocks", []))[:600],
                  location={"project_id": variant_id})
    out_dir = s.project_dir(variant_id) / ("exports" if stage == "export" else "renders")
    out_dir.mkdir(parents=True, exist_ok=True)
    final = out_dir / (
        f"short_{item['index']:02d}_r{project.revision}.mp4"
        if stage == "export" else
        f"preview_short_{item['index']:02d}_r{project.revision}.mp4"
    )
    tmp = out_dir / f".{final.name}.{uuid.uuid4().hex[:8]}.part.mp4"
    record: dict[str, Any] = {}

    def _abort_cleanup() -> None:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass

    if hasattr(ctx, "on_abort"):
        ctx.on_abort(_abort_cleanup)
    try:
        if render_fn is not None:
            render_fn(project, assets, tmp, stage)
        else:
            ffmpeg_backend.render_project(
                s, project, assets, tmp,
                crf=crf, preset=preset, asset_meta=manifest,
                progress=ctx.progress if hasattr(ctx, "progress") else None,
                cancel=(lambda: ctx.cancelled) if hasattr(ctx, "cancelled") else None,
                on_proc=ctx.on_proc if hasattr(ctx, "on_proc") else None,
                record=record,
            )
        if hasattr(ctx, "check"):
            ctx.check()
        from vidcraft.media import probe as _probe

        probed = _probe.probe(s, tmp)
        duration = float(probed.get("duration", 0) or 0)
        if not probed.get("has_video") or duration <= 0:
            raise err("MEDIA", "Rendered short artifact failed probe verification",
                      location={"artifact": str(tmp.name)})
        fold = float(record.get("xfade_applied_sec", 0.0) or 0.0)
        fps = project.timebase.fps_num / max(project.timebase.fps_den, 1)
        expected_duration = project.duration_frames() / fps - fold
        if expected_duration > 0 and abs(duration - expected_duration) > max(0.5, 3.0 / fps):
            raise err("MEDIA", "Rendered short duration does not match timeline",
                      details={"expected_sec": round(expected_duration, 3),
                               "actual_sec": round(duration, 3)})
        if stage == "export":
            post = _qa.post_export(s, tmp, "final")
            if post.get("blocks"):
                raise err("MEDIA", "; ".join(post["blocks"])[:600],
                          location={"artifact": str(tmp.name)})
        replace_file(tmp, final)
        return final
    except Exception:
        _abort_cleanup()
        raise


def start_short_batch(
    s: Settings,
    project_id: str,
    batch_id: str,
    *,
    stage: str = "export",
    crf: int = 18,
    preset: str = "veryfast",
    render_fn: Any = None,
) -> dict[str, Any]:
    """Submit (or resume) a batch preview/export job; completed items are skipped."""
    from vidcraft.storage.jobs import estimate_render, submit

    if stage not in ("preview", "export"):
        raise err("SCHEMA", "stage must be preview|export", location={"stage": stage})
    state = load_batch_state(s, project_id, batch_id)
    state["stage"] = stage
    state["status"] = "running"
    save_batch_state(s, project_id, state)
    revision = load_project(s, project_id).revision
    total = len(state.get("items", []))
    dedupe_key = f"shorts.batch.{stage}|{project_id}|{batch_id}|{revision}|{crf}|{preset}"

    def _work(ctx: Any) -> dict[str, Any]:
        current = load_batch_state(s, project_id, batch_id)
        items = current.get("items", [])
        failed: list[dict[str, Any]] = []
        completed = 0
        n = max(1, len(items))
        for pos, item in enumerate(items):
            if hasattr(ctx, "check"):
                ctx.check()
            status_key = f"{stage}_status"
            path_key = f"{stage}_path"
            if str(item.get(status_key, "pending")) == "completed" and _artifact_ok(
                s, str(item.get(path_key, ""))
            ):
                completed += 1
                if hasattr(ctx, "progress"):
                    ctx.progress(f"batch_{stage}", pos + 1, n)
                continue
            item[status_key] = "running"
            item["status"] = "running"
            item["attempts"] = int(item.get("attempts", 0)) + 1
            item["error"] = None
            save_batch_state(s, project_id, current)
            try:
                out = _render_variant_stage(
                    s, project_id, item, stage=stage, crf=crf, preset=preset,
                    ctx=ctx, render_fn=render_fn,
                )
                item[path_key] = str(out)
                item[status_key] = "completed"
                item["status"] = "completed"
                item["error"] = None
                completed += 1
            except DomainError as exc:
                item[status_key] = "failed"
                item["status"] = "failed"
                item["error"] = exc.payload
                failed.append({"index": item["index"], "error": exc.payload})
            except Exception as exc:  # noqa: BLE001 - record and keep resumable
                if str(type(exc).__name__) == "Cancelled":
                    item[status_key] = "pending"
                    item["status"] = "pending"
                    save_batch_state(s, project_id, current)
                    raise
                item[status_key] = "failed"
                item["status"] = "failed"
                item["error"] = {"code": "MEDIA", "message": str(exc)[:500]}
                failed.append({"index": item["index"],
                               "error": {"code": "MEDIA", "message": str(exc)[:500]}})
            save_batch_state(s, project_id, current)
            if hasattr(ctx, "progress"):
                ctx.progress(f"batch_{stage}", pos + 1, n)
        current["status"] = "failed" if failed else "completed"
        save_batch_state(s, project_id, current)
        artifacts = {
            "batch_id": batch_id,
            "stage": stage,
            "completed": completed,
            "total": len(items),
            "failed": failed,
            "items": [
                {"index": it["index"], "project_id": it["variant_project_id"],
                 "status": it.get(f"{stage}_status"),
                 "path": it.get(f"{stage}_path", "")}
                for it in items
            ],
        }
        if failed:
            raise err("MEDIA", f"Short batch {batch_id} has failed items; resume to retry",
                      location={"batch_id": batch_id, "stage": stage},
                      details={"failed": failed, "completed": completed})
        return artifacts

    estimate = estimate_render(max(1.0, total * 2.0), total, preset)
    rec = submit(s, project_id, f"shorts.batch_{stage}", revision,
                 dedupe_key, estimate, _work)
    state["last_job_id"] = str(rec.get("job_id", ""))
    state["stage"] = stage
    save_batch_state(s, project_id, state)
    return {
        "ok": True,
        "data": {"job": rec, "batch_id": batch_id, "stage": stage},
        "revision": revision,
    }


def resume_short_batch(
    s: Settings,
    project_id: str,
    batch_id: str,
    *,
    stage: str = "export",
    crf: int = 18,
    preset: str = "veryfast",
    render_fn: Any = None,
) -> dict[str, Any]:
    """Resume an interrupted/failed batch; completed & verified items are kept."""
    return start_short_batch(
        s, project_id, batch_id, stage=stage, crf=crf, preset=preset,
        render_fn=render_fn,
    )


def get_short_batch(s: Settings, project_id: str, batch_id: str) -> dict[str, Any]:
    state = load_batch_state(s, project_id, batch_id)
    return {"ok": True, "data": state}


# ---------------------------------------------------------------------------
# High-level director/CLI action orchestrator
# ---------------------------------------------------------------------------


def run_podcast_shorts(
    s: Settings,
    project_id: str,
    brief: dict[str, Any] | None = None,
    *,
    trust_store: Any = None,
) -> dict[str, Any]:
    """Single entry point used by MCP director and CLI."""
    from vidcraft.app.assets import get_assets_manifest

    brief = dict(brief or {})
    mode = str(brief.get("mode") or "plan")
    project = load_project(s, project_id)
    if brief.get("base_revision") is not None and int(brief["base_revision"]) != project.revision:
        raise err("CONFLICT", "Stale project revision",
                  location={"project_id": project_id},
                  details={"current_revision": project.revision,
                           "base_revision": brief["base_revision"]})
    asset_id = str(brief.get("asset_id") or "")
    if not asset_id:
        for track in project.tracks:
            if track.type == "video" and track.clips:
                asset_id = track.clips[0].asset_id
                break
    if mode == "status":
        if not brief.get("batch_id"):
            raise err("SCHEMA", "status needs batch_id")
        return get_short_batch(s, project_id, str(brief["batch_id"]))
    if mode == "batch_preview" or mode == "batch_export":
        stage = "preview" if mode == "batch_preview" else "export"
        batch_id = str(brief.get("batch_id") or "")
        if not batch_id:
            raise err("SCHEMA", f"{mode} needs batch_id or use mode=create first")
        res = start_short_batch(
            s, project_id, batch_id, stage=stage,
            crf=int(brief.get("crf", 30 if stage == "preview" else 18)),
            preset=str(brief.get("preset", "veryfast")),
        )
        return {**res, "data": {**res["data"], "batch": load_batch_state(s, project_id, batch_id)}}
    if mode == "resume_batch":
        batch_id = str(brief.get("batch_id") or "")
        if not batch_id:
            raise err("SCHEMA", "resume_batch needs batch_id")
        res = resume_short_batch(
            s, project_id, batch_id,
            stage=str(brief.get("stage") or "export"),
            crf=int(brief.get("crf", 18)),
            preset=str(brief.get("preset", "veryfast")),
        )
        return {**res, "data": {**res["data"], "batch": load_batch_state(s, project_id, batch_id)}}
    if mode == "reframe":
        clip_id = str(brief.get("clip_id") or "")
        if not clip_id:
            raise err("SCHEMA", "reframe needs clip_id")
        return apply_reframe(
            s, project_id, clip_id,
            dry_run=bool(brief.get("dry_run", False)),
            base_revision=brief.get("base_revision"),
            request_id=str(brief.get("request_id") or ""),
            frames=brief.get("frames"),
            tracks=brief.get("tracks"),
            speaker_activity=brief.get("speaker_activity"),
            scene_cuts_sec=brief.get("scene_cuts_sec"),
            manual_override=brief.get("manual_override"),
            classical_tracking=brief.get("classical_tracking"),
            try_detect=bool(brief.get("try_detect", False)),
            use_classical=bool(brief.get("use_classical", False)),
        )
    if mode not in ("plan", "create", "create_and_preview", "create_and_export"):
        raise err("SCHEMA", f"Unknown podcast_shorts mode {mode!r}",
                  suggestions=[{"mode": m} for m in (
                      "plan", "create", "create_and_preview",
                      "create_and_export", "batch_preview", "batch_export",
                      "resume_batch", "status", "reframe")])
    cues = brief.get("transcript_cues")
    transcript_source = "provided_cues"
    if cues is None:
        asset_manifest = get_assets_manifest(s, project_id)
        if asset_id not in asset_manifest:
            raise err("NOT_FOUND", "Asset is not ingested",
                      location={"asset_id": asset_id})
        tr = load_transcript_for_shorts(
            s, project_id, asset_id,
            transcribe=bool(brief.get("transcribe", False)),
            stt_options=brief.get("stt_options"),
        )
        cues = tr["cues"]
        transcript_source = tr["source"]
    plan = extract_short_candidates(
        cues if isinstance(cues, list) else {"cues": []},
        lang=str(brief.get("lang") or ""),
        max_candidates=int(brief.get("max_candidates", 5)),
        target_duration_ms=float(brief.get("target_duration_ms", 30000.0)),
        min_duration_ms=float(brief.get("min_duration_ms", 8000.0)),
        max_duration_ms=float(brief.get("max_duration_ms", 60000.0)),
        overlap_ratio=float(brief.get("overlap_ratio", 0.2)),
    )
    plan["transcript_source"] = transcript_source
    if mode == "plan":
        return {"ok": True, "data": plan, "revision": project.revision}
    variants_res = create_short_variants(
        s, project_id, list(brief.get("candidates") or plan["candidates"]),
        transcript_cues=list(cues if isinstance(cues, list) else []),
        asset_id=asset_id,
        target_profile=str(brief.get("profile") or "short_vertical"),
        captions=bool(brief.get("captions", True)),
        caption_style=str(brief.get("caption_style") or "caption.punchy_vi"),
        translations=brief.get("translations"),
        bilingual=bool(brief.get("bilingual", True)),
        reframe_options=brief.get("reframe_options"),
        dry_run=bool(brief.get("dry_run", False)),
    )
    if variants_res["count"] == 0 or brief.get("dry_run"):
        return {"ok": True, "data": {"plan": plan, **variants_res},
                "revision": project.revision}
    state = create_batch_state(
        s, project_id, variants_res["variants"],
        batch_id=str(brief.get("batch_id") or ""),
        options={"profile": brief.get("profile", "short_vertical")},
    )
    out_data: dict[str, Any] = {"plan": plan, **variants_res,
                                "batch_id": state["batch_id"],
                                "batch": state}
    if mode in ("create_and_preview", "create_and_export"):
        stage = "preview" if mode == "create_and_preview" else "export"
        started = start_short_batch(
            s, project_id, state["batch_id"], stage=stage,
            crf=int(brief.get("crf", 30 if stage == "preview" else 18)),
            preset=str(brief.get("preset", "veryfast")),
        )
        out_data["job"] = started["data"].get("job")
        out_data["stage"] = stage
    return {"ok": True, "data": out_data, "revision": project.revision}


__all__ = [
    "apply_reframe",
    "create_batch_state",
    "create_short_variants",
    "extract_short_candidates",
    "generate_reframe_keyframes",
    "get_short_batch",
    "load_batch_state",
    "load_transcript_for_shorts",
    "next_pending_items",
    "reframe_clip_plan",
    "resume_short_batch",
    "run_podcast_shorts",
    "save_batch_state",
    "score_candidate",
    "segment_topics",
    "snap_to_sentence_boundary",
    "start_short_batch",
]

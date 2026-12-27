"""Wave 13 speech quality, multilingual STT/alignment, long-form drift, and audio artifact evaluation.

Usage:
    PYTHONPATH=/tmp/vidcraft-wave13-production/src \
    VIDCRAFT_VIENEU_PYTHON=/tmp/vidcraft-wave11-vieneu-python/bin/python \
    VIDCRAFT_VIENEU_HUB_CACHE=/home/kien/.cache/huggingface/hub \
    uv run --no-sync python bench/eval_wave13_speech.py --out /tmp/vidcraft-wave13-evidence/speech_eval
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import shutil
import subprocess
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from vidcraft.ai import tts_vieneu
from vidcraft.ai.tts import TtsRequest, TtsSpan, synthesize_speech
from vidcraft.media.align import align_script_to_audio, suppress_text_repetition_loops

DEFAULT_WHISPER_PYTHON = Path("/tmp/vidcraft-wave11-vieneu-python/bin/python")
DEFAULT_HUB_CACHE = Path("/home/kien/.cache/huggingface/hub")
DEFAULT_VIENEU_PYTHON = Path("/tmp/vidcraft-wave11-vieneu-python/bin/python")
DEFAULT_OUT_DIR = Path("/tmp/vidcraft-wave13-evidence/speech_eval")
WHISPER_TIERS = ("tiny", "small", "medium", "large-v3-turbo")

METHODOLOGY_NOTE = (
    "Controlled synthetic TTS stress evaluation unless a consented natural speech manifest is provided "
    "via --manifest. Formant eSpeak NG voices (vi, vi-vn-x-central, vi-vn-x-south) and VieNeu neural "
    "preset (minh-quan) are explicitly tagged by synthesis engine and are NEVER mislabeled as natural "
    "human regional speakers. Human listening evaluation remains pending until native raters complete "
    "the generated blind listening sheet."
)


@dataclass(frozen=True)
class CorpusItem:
    item_id: str
    category: str
    expected_lang: str
    script: str
    spans: tuple[tuple[str, str], ...]
    language_spans: tuple[dict[str, Any], ...] = ()
    espeak_voice: str | None = None
    technical_terms: tuple[str, ...] = ()
    source_kind: str = "synthetic_tts"
    speaker_style: str = "tts_preset"
    accent_note: str = ""
    audio_path: Path | None = None


def _span(text: str, sub: str, lang: str) -> dict[str, Any]:
    idx = text.index(sub)
    return {"start_char": idx, "end_char": idx + len(sub), "lang": lang}


def _build_corpus(manifest_path: Path | None = None) -> tuple[list[CorpusItem], bool]:
    mixed1 = "Hệ thống dự báo thủy văn đọc đường hydrograph qua API trên cụm Kubernetes."
    mixed2 = "Trình dựng video kết hợp WebGL2 với FFmpeg để xuất khung hình qua API cục bộ."

    items: list[CorpusItem] = [
        CorpusItem(
            item_id="vi_northern_lexicon",
            category="vi_northern_lexicon",
            expected_lang="vi",
            script="Hà Nội mùa thu có gió nhẹ, cốc trà đá, bát phở nóng và lễ hội bên hồ Gươm.",
            spans=(("vi", "Hà Nội mùa thu có gió nhẹ, cốc trà đá, bát phở nóng và lễ hội bên hồ Gươm."),),
            espeak_voice="vi",
            accent_note="Northern lexical prompt; synthetic TTS only",
        ),
        CorpusItem(
            item_id="vi_central_lexicon",
            category="vi_central_lexicon",
            expected_lang="vi",
            script="Người dân xứ Huế nấu bún bò, trưa ni trời nắng gắt, chảo lửa mùa nắng ngoài sông Hương.",
            spans=(("vi", "Người dân xứ Huế nấu bún bò, trưa ni trời nắng gắt, chảo lửa mùa nắng ngoài sông Hương."),),
            espeak_voice="vi-vn-x-central",
            accent_note="Central lexical prompt; synthetic TTS only",
        ),
        CorpusItem(
            item_id="vi_southern_lexicon",
            category="vi_southern_lexicon",
            expected_lang="vi",
            script="Sài Gòn buổi sáng uống ly cà phê sữa đá, ghé chợ Bến Thành mua trái thơm mùa nắng.",
            spans=(("vi", "Sài Gòn buổi sáng uống ly cà phê sữa đá, ghé chợ Bến Thành mua trái thơm mùa nắng."),),
            espeak_voice="vi-vn-x-south",
            accent_note="Southern lexical prompt; synthetic TTS only",
        ),
        CorpusItem(
            item_id="vi_tonal_minimal_pairs",
            category="vi_tonal_minimal_pairs",
            expected_lang="vi",
            script="Ma má mà mả mã mạ, ba bá bà bả bã bạ, la lá là lả lã lạ.",
            spans=(("vi", "Ma má mà mả mã mạ, ba bá bà bả bã bạ, la lá là lả lã lạ."),),
            espeak_voice="vi",
            accent_note="Six-tone Vietnamese minimal pair stress test",
        ),
        CorpusItem(
            item_id="en_technical",
            category="en_technical",
            expected_lang="en",
            script="Deterministic rational timebase rendering prevents cumulative drift across Kubernetes timelines.",
            spans=(("en", "Deterministic rational timebase rendering prevents cumulative drift across Kubernetes timelines."),),
            technical_terms=("timebase", "Kubernetes"),
        ),
        CorpusItem(
            item_id="mixed_hydro_k8s",
            category="mixed_vi_en",
            expected_lang="vi",
            script=mixed1,
            spans=(
                ("vi", "Hệ thống dự báo thủy văn đọc đường "),
                ("en", "hydrograph"),
                ("vi", " qua "),
                ("en", "API"),
                ("vi", " trên cụm "),
                ("en", "Kubernetes."),
            ),
            language_spans=(
                _span(mixed1, "hydrograph", "en"),
                _span(mixed1, "API", "en"),
                _span(mixed1, "Kubernetes", "en"),
            ),
            technical_terms=("hydrograph", "API", "Kubernetes"),
        ),
        CorpusItem(
            item_id="mixed_webgl_ffmpeg",
            category="mixed_vi_en",
            expected_lang="vi",
            script=mixed2,
            spans=(
                ("vi", "Trình dựng video kết hợp "),
                ("en", "WebGL2"),
                ("vi", " với "),
                ("en", "FFmpeg"),
                ("vi", " để xuất khung hình qua "),
                ("en", "API"),
                ("vi", " cục bộ."),
            ),
            language_spans=(
                _span(mixed2, "WebGL2", "en"),
                _span(mixed2, "FFmpeg", "en"),
                _span(mixed2, "API", "en"),
            ),
            technical_terms=("WebGL2", "FFmpeg", "API"),
        ),
    ]

    natural_available = False
    if manifest_path is not None and manifest_path.is_file():
        raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = raw_manifest.get("samples", []) if isinstance(raw_manifest, dict) else raw_manifest
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("consented", False):
                continue
            aud = Path(str(entry["audio_path"]))
            if not aud.is_file():
                continue
            natural_available = True
            items.append(
                CorpusItem(
                    item_id=str(entry["id"]),
                    category=str(entry.get("domain", "natural_consented")),
                    expected_lang=str(entry.get("lang", "vi")),
                    script=str(entry["transcript"]),
                    spans=((str(entry.get("lang", "vi")), str(entry["transcript"])),),
                    technical_terms=tuple(entry.get("technical_terms", ())),
                    source_kind="natural_consented",
                    speaker_style=str(entry.get("speaker_style", "natural_human")),
                    accent_note=str(entry.get("accent", "")),
                    audio_path=aud,
                )
            )
    return items, natural_available


def _levenshtein(seq_a: list[str] | str, seq_b: list[str] | str) -> int:
    n, m = len(seq_a), len(seq_b)
    if n == 0:
        return m
    if m == 0:
        return n
    prev = list(range(m + 1))
    for i in range(1, n + 1):
        curr = [i]
        ai = seq_a[i - 1]
        for j in range(1, m + 1):
            cost = 0 if ai == seq_b[j - 1] else 1
            curr.append(min(curr[-1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _norm_words(text: str) -> list[str]:
    nfc = unicodedata.normalize("NFC", text).casefold()
    cleaned = "".join(ch if unicodedata.category(ch)[0] in ("L", "N") else " " for ch in nfc)
    return cleaned.split()


def compute_wer_cer(reference: str, hypothesis: str) -> tuple[float, float]:
    """Compute normalized Word Error Rate and Character Error Rate."""
    ref_w = _norm_words(reference)
    hyp_w = _norm_words(hypothesis)
    wer = _levenshtein(ref_w, hyp_w) / float(max(1, len(ref_w)))
    ref_c = " ".join(ref_w)
    hyp_c = " ".join(hyp_w)
    cer = _levenshtein(ref_c, hyp_c) / float(max(1, len(ref_c)))
    return round(wer, 4), round(cer, 4)


def _term_preservation_ratio(terms: tuple[str, ...], hypothesis: str) -> float | None:
    if not terms:
        return None
    hyp_folded = " ".join(_norm_words(hypothesis))
    hits = 0
    for term in terms:
        term_norm = " ".join(_norm_words(term))
        if term_norm and term_norm in hyp_folded:
            hits += 1
    return round(hits / float(len(terms)), 4)


def _add_pink_noise_snr(src_wav: Path, dst_wav: Path, snr_db: float, seed: int = 12) -> None:
    audio, sr = sf.read(str(src_wav), dtype="float32", always_2d=False)
    if getattr(audio, "ndim", 1) > 1:
        audio = audio.mean(axis=1, dtype="float32")
    rng = np.random.default_rng(seed)
    white = rng.standard_normal(len(audio)).astype(np.float32)
    pink = np.empty_like(white)
    acc = 0.0
    for i, val in enumerate(white):
        acc = 0.85 * acc + 0.15 * float(val)
        pink[i] = acc
    rms_sig = float(np.sqrt(np.mean(audio * audio))) or 1e-4
    rms_noise = float(np.sqrt(np.mean(pink * pink))) or 1e-4
    target_noise_rms = rms_sig / (10.0 ** (snr_db / 20.0))
    noisy = np.clip(audio + pink * (target_noise_rms / rms_noise), -0.99, 0.99)
    sf.write(str(dst_wav), noisy.astype(np.float32), sr, subtype="PCM_16")


def _audio_artifact_metrics(wav_path: Path) -> dict[str, Any]:
    audio, sr = sf.read(str(wav_path), dtype="float32", always_2d=False)
    if getattr(audio, "ndim", 1) > 1:
        audio = audio.mean(axis=1, dtype="float32")
    audio = np.asarray(audio, dtype=np.float32)
    duration_sec = round(len(audio) / float(sr), 4) if sr > 0 else 0.0
    rms = float(np.sqrt(np.mean(audio * audio))) if audio.size else 0.0
    rms_dbfs = round(20.0 * math.log10(max(1e-9, rms)), 2)

    # Approximate true peak via 4x linear/polyphase upsampled peak check & sample peak.
    sample_peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if audio.size >= 4:
        old_idx = np.arange(len(audio), dtype=np.float64)
        new_idx = np.linspace(0.0, float(len(audio) - 1), num=len(audio) * 4)
        up = np.interp(new_idx, old_idx, audio.astype(np.float64))
        true_peak = max(sample_peak, float(np.max(np.abs(up))))
    else:
        true_peak = sample_peak
    true_peak_dbfs = round(20.0 * math.log10(max(1e-9, true_peak)), 2)
    clipping_count = int(np.sum(np.abs(audio) >= 0.999))

    win = max(1, int(sr * 0.01))
    n_frames = len(audio) // win
    if n_frames > 0:
        frames = audio[: n_frames * win].reshape(n_frames, win)
        frame_rms = np.sqrt(np.mean(frames * frames, axis=1))
        silence_thresh = 10.0 ** (-45.0 / 20.0)
        silence_ratio = round(float(np.mean(frame_rms < silence_thresh)), 4)
    else:
        silence_ratio = 0.0

    return {
        "sample_rate": int(sr),
        "duration_sec": duration_sec,
        "silence_ratio": silence_ratio,
        "clipping_count": clipping_count,
        "rms_dbfs": rms_dbfs,
        "true_peak_dbfs": true_peak_dbfs,
    }


def _synthesize_espeak(item: CorpusItem, out_wav: Path, *, wpm: int | None = None) -> None:
    if (item.espeak_voice and item.espeak_voice != "vi") or wpm is not None:
        espeak_bin = shutil.which("espeak-ng")
        if espeak_bin is None:
            raise RuntimeError("espeak-ng binary not found on PATH")
        voice = item.espeak_voice or ("en-US" if item.expected_lang == "en" else "vi")
        cmd = [espeak_bin, "-v", voice]
        if wpm is not None:
            cmd.extend(["-s", str(wpm)])
        cmd.extend(["-w", str(out_wav), item.script])
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=30, shell=False)
        return
    voice = "en-US" if item.expected_lang == "en" else "vi"
    req = TtsRequest(
        voice_id=voice,
        spans=tuple(
            TtsSpan(lang=("en-US" if sp_lang == "en" else "vi"), text=sp_text)
            for sp_lang, sp_text in item.spans
        ),
    )
    synthesize_speech(req, out_wav, backend="espeak-ng")


def _synthesize_vieneu(item: CorpusItem, out_wav: Path) -> None:
    req = TtsRequest(
        voice_id="minh-quan",
        spans=tuple(TtsSpan(lang=sp_lang, text=sp_text) for sp_lang, sp_text in item.spans),
    )
    synthesize_speech(req, out_wav, backend="vieneu-turbo")


def _trim_active_speech(wav_path: Path, target_sr: int = 16000) -> np.ndarray:
    audio, sr = sf.read(str(wav_path), dtype="float32", always_2d=False)
    if getattr(audio, "ndim", 1) > 1:
        audio = audio.mean(axis=1, dtype="float32")
    if sr != target_sr:
        target_len = max(1, int(round(len(audio) * (target_sr / float(sr)))))
        audio = np.interp(
            np.linspace(0.0, 1.0, num=target_len, endpoint=False),
            np.linspace(0.0, 1.0, num=len(audio), endpoint=False),
            audio,
        ).astype(np.float32)
    win = 160
    n_frames = len(audio) // win
    if n_frames <= 0:
        return audio
    rms = np.sqrt(np.mean(audio[: n_frames * win].reshape(n_frames, win) ** 2, axis=1))
    thresh = max(1e-4, float(np.percentile(rms, 95)) * 0.05)
    active = np.where(rms >= thresh)[0]
    if active.size == 0:
        return audio
    s_idx = max(0, int(active[0]) * win)
    e_idx = min(len(audio), int(active[-1] + 1) * win)
    return audio[s_idx:e_idx]


def _build_concat_ground_truth(
    tmp_dir: Path,
    chunks: list[tuple[str, str]],
    tts_backend: str,
    *,
    tag: str,
    lead_ms: int = 500,
    gap_ms: int = 400,
    tail_ms: int = 300,
) -> tuple[Path, str, list[dict[str, Any]]]:
    sr = 16000
    parts: list[np.ndarray] = [np.zeros(sr * lead_ms // 1000, dtype=np.float32)]
    cursor_ms = lead_ms
    gt_words: list[dict[str, Any]] = []
    cache_seg: dict[tuple[str, str], np.ndarray] = {}
    for idx, (lang_code, word_text) in enumerate(chunks):
        key = (lang_code, word_text)
        active = cache_seg.get(key)
        if active is None:
            seg_wav = tmp_dir / f"gt_{tag}_{tts_backend}_{idx}.wav"
            if tts_backend == "vieneu-turbo":
                req = TtsRequest(voice_id="minh-quan", spans=(TtsSpan(lang=lang_code, text=word_text),))
                synthesize_speech(req, seg_wav, backend="vieneu-turbo")
            else:
                voice = "en-US" if lang_code == "en" else "vi"
                req = TtsRequest(
                    voice_id=voice,
                    spans=(TtsSpan(lang="en-US" if lang_code == "en" else "vi", text=word_text),),
                )
                synthesize_speech(req, seg_wav, backend="espeak-ng")
            active = _trim_active_speech(seg_wav, sr)
            cache_seg[key] = active
        dur_ms = int(round(len(active) * 1000.0 / sr))
        parts.append(active)
        gt_words.append({
            "text": word_text,
            "lang": lang_code,
            "gt_start_ms": cursor_ms,
            "gt_end_ms": cursor_ms + dur_ms,
        })
        cursor_ms += dur_ms
        if idx < len(chunks) - 1:
            parts.append(np.zeros(sr * gap_ms // 1000, dtype=np.float32))
            cursor_ms += gap_ms
    parts.append(np.zeros(sr * tail_ms // 1000, dtype=np.float32))
    combined = np.concatenate(parts)
    out_wav = tmp_dir / f"concat_gt_{tag}_{tts_backend}.wav"
    sf.write(str(out_wav), combined, sr, subtype="PCM_16")
    script = " ".join(w for _, w in chunks)
    return out_wav, script, gt_words


def compute_long_form_drift(segments: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute early/mid/late timing MAE, signed bias, and start-vs-end drift from GT segments."""
    if not segments:
        return {
            "segment_count": 0,
            "mae_ms": None,
            "rmse_ms": None,
            "p95_ms": None,
            "max_err_ms": None,
            "early_mae_ms": None,
            "mid_mae_ms": None,
            "late_mae_ms": None,
            "early_signed_bias_ms": None,
            "late_signed_bias_ms": None,
            "start_vs_end_drift_ms": None,
        }
    all_abs: list[int] = []
    for seg in segments:
        all_abs.extend([int(seg["start_abs_err_ms"]), int(seg["end_abs_err_ms"])])
    sorted_abs = sorted(all_abs)
    p95_idx = min(len(sorted_abs) - 1, int(math.ceil(0.95 * len(sorted_abs))) - 1)
    rmse = math.sqrt(sum(e * e for e in all_abs) / float(len(all_abs)))

    n = len(segments)
    third = max(1, n // 3)
    early = segments[:third]
    mid = segments[third : 2 * third] or segments[third:]
    late = segments[-third:]

    def _mae(chunk: list[dict[str, Any]]) -> float:
        errs = [e for s in chunk for e in (int(s["start_abs_err_ms"]), int(s["end_abs_err_ms"]))]
        return round(sum(errs) / float(len(errs)), 2)

    def _signed_bias(chunk: list[dict[str, Any]]) -> float:
        biases = [
            (int(s["pred_start_ms"]) - int(s["gt_start_ms"]))
            for s in chunk
        ] + [
            (int(s["pred_end_ms"]) - int(s["gt_end_ms"]))
            for s in chunk
        ]
        return round(sum(biases) / float(len(biases)), 2)

    early_bias = _signed_bias(early)
    late_bias = _signed_bias(late)
    return {
        "segment_count": n,
        "mae_ms": round(sum(all_abs) / float(len(all_abs)), 2),
        "rmse_ms": round(rmse, 2),
        "p95_ms": sorted_abs[p95_idx],
        "max_err_ms": max(all_abs),
        "early_mae_ms": _mae(early),
        "mid_mae_ms": _mae(mid),
        "late_mae_ms": _mae(late),
        "early_signed_bias_ms": early_bias,
        "late_signed_bias_ms": late_bias,
        "start_vs_end_drift_ms": round(abs(late_bias - early_bias), 2),
    }


_BATCH_STT_SCRIPT = """
import inspect
import json
import os
import resource
import sys
import time
import wave
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel
from faster_whisper.utils import download_model

model_name = sys.argv[1]
manifest_path = Path(sys.argv[2])
tasks = json.loads(manifest_path.read_text(encoding="utf-8"))

model_path = str(Path(download_model(model_name, local_files_only=True)).resolve())
t_load0 = time.perf_counter()
model = WhisperModel(model_path, device="cpu", compute_type="int8", cpu_threads=min(8, os.cpu_count() or 4), local_files_only=True)
load_sec = round(time.perf_counter() - t_load0, 4)

try:
    sig_params = inspect.signature(model.transcribe).parameters
    accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
except (ValueError, TypeError):
    sig_params = {}
    accepts_kw = False

def _build_kwargs(vad_filter, *, hardened):
    kw = {
        "language": None,
        "beam_size": 5,
        "temperature": 0.0,
        "vad_filter": vad_filter,
        "word_timestamps": True,
        "condition_on_previous_text": False,
    }
    if hardened:
        for opt_name, opt_val in (
            ("compression_ratio_threshold", 2.4),
            ("no_speech_threshold", 0.6),
            ("hallucination_silence_threshold", 1.0),
        ):
            if accepts_kw or opt_name in sig_params:
                kw[opt_name] = opt_val
    return kw

results = []
for item in tasks:
    wav_path = item["wav_path"]
    with wave.open(wav_path, "rb") as wf:
        sr = wf.getframerate()
        ch = wf.getnchannels()
        raw = wf.readframes(wf.getnframes())
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        audio = audio.reshape(-1, ch).mean(axis=1, dtype=np.float32)
    if sr != 16000:
        target_len = max(1, int(round(len(audio) * (16000.0 / float(sr)))))
        audio = np.interp(
            np.linspace(0.0, 1.0, num=target_len, endpoint=False),
            np.linspace(0.0, 1.0, num=len(audio), endpoint=False),
            audio,
        ).astype(np.float32)
    audio_sec = len(audio) / 16000.0
    t0 = time.perf_counter()
    segs, info = model.transcribe(audio, **_build_kwargs(True, hardened=True))
    seg_list = list(segs)
    if not seg_list:
        segs, info = model.transcribe(audio, **_build_kwargs(False, hardened=True))
        seg_list = list(segs)
    decode_sec = time.perf_counter() - t0
    hyp_text = " ".join((s.text or "").strip() for s in seg_list).strip()
    results.append({
        "key": item["key"],
        "detected_lang": str(getattr(info, "language", "") or ""),
        "language_probability": round(float(getattr(info, "language_probability", 0.0) or 0.0), 4),
        "raw_hypothesis": hyp_text,
        "audio_sec": round(audio_sec, 4),
        "decode_sec": round(decode_sec, 4),
        "rtf": round(decode_sec / audio_sec, 4) if audio_sec > 0 else None,
    })

peak_rss_mb = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2)
print(json.dumps({
    "model": model_name,
    "model_path": model_path,
    "load_sec": load_sec,
    "peak_rss_mb": peak_rss_mb,
    "results": results,
}, ensure_ascii=False))
"""


def _run_batch_stt(
    whisper_python: Path,
    hub_cache: Path,
    model_name: str,
    tasks: list[dict[str, str]],
    tmp_dir: Path,
) -> dict[str, Any]:
    manifest = tmp_dir / f"stt_tasks_{model_name}.json"
    manifest.write_text(json.dumps(tasks, ensure_ascii=False), encoding="utf-8")
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_CACHE": str(hub_cache),
        "HF_HOME": str(hub_cache.parent),
    }
    proc = subprocess.run(
        [str(whisper_python), "-I", "-c", _BATCH_STT_SCRIPT, model_name, str(manifest)],
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
        check=True,
        shell=False,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _emit_human_listening_protocol(out_dir: Path, stimuli: list[dict[str, Any]]) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(13)
    shuffled = list(stimuli)
    rng.shuffle(shuffled)
    evaluator_items = []
    blinding_key = {}
    for idx, stim in enumerate(shuffled, start=1):
        blind_id = f"stim_{idx:03d}"
        stim_item: CorpusItem = stim["item"]
        evaluator_items.append({
            "stimulus_id": blind_id,
            "category": stim_item.category,
            "expected_lang": stim_item.expected_lang,
            "prompt_text": stim_item.script,
            "duration_sec": stim["duration_sec"],
            "ratings": {
                "intelligibility_1_to_5": None,
                "naturalness_mos_1_to_5": None,
                "regional_appropriateness_1_to_5": None,
                "code_switching_smoothness_1_to_5": None,
                "pronunciation_errors_notes": "",
            },
        })
        blinding_key[blind_id] = {
            "source_key": stim["key"],
            "tts_backend": stim["tts_backend"],
            "voice_id": stim["voice_id"],
            "condition": stim["condition"],
        }

    sheet_json = out_dir / "human_listening_sheet.json"
    sheet_json.write_text(
        json.dumps(
            {
                "protocol_version": "1",
                "human_listening_completed": False,
                "instructions": (
                    "Blind evaluation protocol for native Northern, Central, and Southern Vietnamese "
                    "and bilingual technical listeners. Rate each stimulus 1 (bad) to 5 (excellent) "
                    "before consulting blinding_key."
                ),
                "stimuli": evaluator_items,
                "blinding_key": blinding_key,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    lines = [
        "# Wave 13 Blind Human Listening Evaluation Sheet",
        "",
        "Status: **Pending human rating (`human_listening_completed: false`)**",
        "",
        "| Stimulus | Category | Lang | Duration (s) | Prompt | Intelligibility (1-5) | Naturalness MOS (1-5) | Regional Fit (1-5) | Code-Switch (1-5) | Notes |",
        "|---|---|---|---:|---|---|---|---|---|---|",
    ]
    for item in evaluator_items:
        lines.append(
            f"| `{item['stimulus_id']}` | `{item['category']}` | `{item['expected_lang']}` | "
            f"{item['duration_sec']} | {item['prompt_text']} | _ | _ | _ | _ | |"
        )
    sheet_md = out_dir / "human_listening_sheet.md"
    sheet_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return sheet_json, sheet_md


def run_evaluation(
    out_dir: Path,
    *,
    whisper_python: Path = DEFAULT_WHISPER_PYTHON,
    hub_cache: Path = DEFAULT_HUB_CACHE,
    vieneu_python: Path = DEFAULT_VIENEU_PYTHON,
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    os.environ.setdefault("VIDCRAFT_VIENEU_PYTHON", str(vieneu_python))
    os.environ.setdefault("VIDCRAFT_VIENEU_HUB_CACHE", str(hub_cache))
    os.environ.setdefault("VIDCRAFT_VIENEU_IDLE_SEC", "180")
    os.environ.setdefault("VIDCRAFT_WHISPER_PYTHON", str(whisper_python))
    os.environ.setdefault("VIDCRAFT_WHISPER_HUB_CACHE", str(hub_cache))

    out_dir.mkdir(parents=True, exist_ok=True)
    tts_vieneu.shutdown_warm_worker()

    corpus, natural_available = _build_corpus(manifest_path)
    clips: list[dict[str, Any]] = []
    audio_artifacts: list[dict[str, Any]] = []
    repeatability_checks: dict[str, Any] = {}

    with tempfile.TemporaryDirectory(prefix="vidcraft-w13-speech-eval-") as td:
        tmp_dir = Path(td)

        # 1. Synthesize corpus across clean, 15 dB SNR, 10 dB SNR, and speaking-rate variants.
        for item in corpus:
            if item.audio_path is not None:
                clips.append({
                    "key": f"{item.item_id}__natural__clean",
                    "item": item,
                    "tts_backend": "natural_human",
                    "voice_id": item.speaker_style,
                    "condition": "clean",
                    "wav_path": item.audio_path,
                    "duration_sec": _audio_artifact_metrics(item.audio_path)["duration_sec"],
                })
                continue

            for backend in ("espeak-ng", "vieneu-turbo"):
                wav_clean = tmp_dir / f"{item.item_id}__{backend}__clean.wav"
                if backend == "espeak-ng":
                    _synthesize_espeak(item, wav_clean)
                    voice_id = item.espeak_voice or ("en-US" if item.expected_lang == "en" else "vi")
                else:
                    _synthesize_vieneu(item, wav_clean)
                    voice_id = "minh-quan"
                metrics = _audio_artifact_metrics(wav_clean)
                sha_clean = hashlib.sha256(wav_clean.read_bytes()).hexdigest()
                audio_artifacts.append({
                    "key": f"{item.item_id}__{backend}__clean",
                    "item_id": item.item_id,
                    "tts_backend": backend,
                    "voice_id": voice_id,
                    "sha256": sha_clean,
                    **metrics,
                })
                clips.append({
                    "key": f"{item.item_id}__{backend}__clean",
                    "item": item,
                    "tts_backend": backend,
                    "voice_id": voice_id,
                    "condition": "clean",
                    "wav_path": wav_clean,
                    "duration_sec": metrics["duration_sec"],
                })

                if item.item_id in ("vi_northern_lexicon", "en_technical", "mixed_hydro_k8s"):
                    for snr_db, cond in ((15.0, "noisy_15db_snr"), (10.0, "noisy_10db_snr")):
                        wav_noisy = tmp_dir / f"{item.item_id}__{backend}__snr{int(snr_db)}db.wav"
                        _add_pink_noise_snr(wav_clean, wav_noisy, snr_db=snr_db)
                        clips.append({
                            "key": f"{item.item_id}__{backend}__snr{int(snr_db)}db",
                            "item": item,
                            "tts_backend": backend,
                            "voice_id": voice_id,
                            "condition": cond,
                            "wav_path": wav_noisy,
                            "duration_sec": metrics["duration_sec"],
                        })

        # Speaking rate variants for eSpeak NG (slow=130wpm, normal=175wpm, fast=225wpm)
        rate_item = next(c for c in corpus if c.item_id == "vi_northern_lexicon")
        for rate_label, wpm in (("rate_slow", 130), ("rate_normal", 175), ("rate_fast", 225)):
            wav_rate = tmp_dir / f"vi_northern_lexicon__espeak-ng__{rate_label}.wav"
            _synthesize_espeak(rate_item, wav_rate, wpm=wpm)
            clips.append({
                "key": f"vi_northern_lexicon__espeak-ng__{rate_label}",
                "item": rate_item,
                "tts_backend": "espeak-ng",
                "voice_id": f"vi@{wpm}wpm",
                "condition": rate_label,
                "wav_path": wav_rate,
                "duration_sec": _audio_artifact_metrics(wav_rate)["duration_sec"],
            })

        # SHA repeatability check for TTS engines.
        for backend in ("espeak-ng", "vieneu-turbo"):
            rep_wav1 = tmp_dir / f"rep1_{backend}.wav"
            rep_wav2 = tmp_dir / f"rep2_{backend}.wav"
            rep_item = next(c for c in corpus if c.item_id == "mixed_hydro_k8s")
            if backend == "espeak-ng":
                _synthesize_espeak(rep_item, rep_wav1)
                _synthesize_espeak(rep_item, rep_wav2)
            else:
                _synthesize_vieneu(rep_item, rep_wav1)
                _synthesize_vieneu(rep_item, rep_wav2)
            s1 = hashlib.sha256(rep_wav1.read_bytes()).hexdigest()
            s2 = hashlib.sha256(rep_wav2.read_bytes()).hexdigest()
            repeatability_checks[backend] = {"sha1": s1, "sha2": s2, "identical": s1 == s2}

        # 2. Short concatenated GT + 60-90s long-form concatenated GT for drift evaluation.
        short_chunks = [("vi", "Hệ thống"), ("en", "Kubernetes"), ("en", "WebGL2"), ("en", "API")]
        short_wav, short_script, short_gt = _build_concat_ground_truth(
            tmp_dir, short_chunks, "vieneu-turbo", tag="short",
        )
        long_unit = [
            ("vi", "Hà Nội"),
            ("vi", "mùa thu"),
            ("vi", "có"),
            ("vi", "gió nhẹ"),
            ("en", "Kubernetes"),
            ("en", "WebGL2"),
            ("en", "FFmpeg"),
            ("en", "API"),
        ]
        # ~32 segments with 1200ms inter-segment pauses -> ~65-75 seconds total duration.
        long_chunks = long_unit * 4
        long_wav, long_script, long_gt = _build_concat_ground_truth(
            tmp_dir, long_chunks, "espeak-ng", tag="longform", lead_ms=600, gap_ms=1400, tail_ms=600,
        )
        long_dur_sec = _audio_artifact_metrics(long_wav)["duration_sec"]

        tts_vieneu.shutdown_warm_worker()

        # 3. Evaluate all 4 local Whisper tiers.
        stt_tasks = [{"key": c["key"], "wav_path": str(c["wav_path"])} for c in clips]
        clip_lookup = {c["key"]: c for c in clips}
        model_reports: dict[str, Any] = {}

        for model_name in WHISPER_TIERS:
            batch = _run_batch_stt(whisper_python, hub_cache, model_name, stt_tasks, tmp_dir)
            per_clip: list[dict[str, Any]] = []
            lid_errors = 0
            raw_rep_count = 0
            guarded_rep_count = 0

            for row in batch["results"]:
                meta = clip_lookup[row["key"]]
                item = meta["item"]
                raw_hyp = row["raw_hypothesis"]
                guarded_hyp, had_rep = suppress_text_repetition_loops(raw_hyp)
                if had_rep:
                    raw_rep_count += 1
                _, still_rep = suppress_text_repetition_loops(guarded_hyp)
                if still_rep:
                    guarded_rep_count += 1

                raw_wer, raw_cer = compute_wer_cer(item.script, raw_hyp)
                wer, cer = compute_wer_cer(item.script, guarded_hyp)
                lid_match = row["detected_lang"] == item.expected_lang
                if not lid_match:
                    lid_errors += 1
                term_pres = _term_preservation_ratio(item.technical_terms, guarded_hyp)

                per_clip.append({
                    "key": row["key"],
                    "item_id": item.item_id,
                    "category": item.category,
                    "tts_backend": meta["tts_backend"],
                    "condition": meta["condition"],
                    "expected_lang": item.expected_lang,
                    "detected_lang": row["detected_lang"],
                    "lid_correct": lid_match,
                    "raw_wer": raw_wer,
                    "raw_cer": raw_cer,
                    "wer": wer,
                    "cer": cer,
                    "repetition_loop_detected": had_rep,
                    "term_preservation": term_pres,
                    "rtf": row["rtf"],
                    "audio_sec": row["audio_sec"],
                    "decode_sec": row["decode_sec"],
                    "reference": item.script,
                    "raw_hypothesis": raw_hyp,
                    "hypothesis": guarded_hyp,
                })

            clean_rows = [r for r in per_clip if r["condition"] == "clean"]
            n15_rows = [r for r in per_clip if r["condition"] == "noisy_15db_snr"]
            n10_rows = [r for r in per_clip if r["condition"] == "noisy_10db_snr"]
            matched_keys = {(r["item_id"], r["tts_backend"]) for r in n15_rows}
            clean_matched = [r for r in clean_rows if (r["item_id"], r["tts_backend"]) in matched_keys]
            clean_matched_mean = round(sum(r["wer"] for r in clean_matched) / len(clean_matched), 4)
            n15_mean = round(sum(r["wer"] for r in n15_rows) / len(n15_rows), 4)
            n10_mean = round(sum(r["wer"] for r in n10_rows) / len(n10_rows), 4)
            espeak_clean = [r for r in clean_rows if r["tts_backend"] == "espeak-ng"]
            vieneu_clean = [r for r in clean_rows if r["tts_backend"] == "vieneu-turbo"]
            term_vals = [r["term_preservation"] for r in per_clip if r["term_preservation"] is not None]
            rate_rows = {
                r["condition"]: r["wer"]
                for r in per_clip
                if r["condition"].startswith("rate_")
            }

            model_reports[model_name] = {
                "model_path": batch["model_path"],
                "load_sec": batch["load_sec"],
                "peak_rss_mb": batch["peak_rss_mb"],
                "mean_rtf": round(sum(r["rtf"] for r in per_clip if r["rtf"] is not None) / len(per_clip), 4),
                "mean_wer": round(sum(r["wer"] for r in per_clip) / len(per_clip), 4),
                "mean_cer": round(sum(r["cer"] for r in per_clip) / len(per_clip), 4),
                "raw_mean_wer": round(sum(r["raw_wer"] for r in per_clip) / len(per_clip), 4),
                "clean_mean_wer": round(sum(r["wer"] for r in clean_rows) / len(clean_rows), 4),
                "clean_matched_noisy_mean_wer": clean_matched_mean,
                "noisy_15db_mean_wer": n15_mean,
                "noisy_10db_mean_wer": n10_mean,
                "noisy_15db_delta_wer": round(n15_mean - clean_matched_mean, 4),
                "noisy_10db_delta_wer": round(n10_mean - clean_matched_mean, 4),
                "espeak_clean_mean_wer": round(sum(r["wer"] for r in espeak_clean) / len(espeak_clean), 4),
                "vieneu_clean_mean_wer": round(sum(r["wer"] for r in vieneu_clean) / len(vieneu_clean), 4),
                "rate_variants_wer": rate_rows,
                "language_id_error_rate": round(lid_errors / len(per_clip), 4),
                "code_switching_term_preservation": round(sum(term_vals) / len(term_vals), 4) if term_vals else None,
                "repetition_hallucination_rate_raw": round(raw_rep_count / len(per_clip), 4),
                "repetition_hallucination_rate_guarded": round(guarded_rep_count / len(per_clip), 4),
                "clips": per_clip,
            }

        # 4. Forced alignment timing accuracy (short mixed + 60-90s long-form drift) & regression check.
        def _eval_alignment_fixture(name: str, wav_p: Path, script_txt: str, gt_list: list[dict[str, Any]]) -> dict[str, Any]:
            spans: list[dict[str, Any]] = []
            pos = 0
            for gw in gt_list:
                txt = gw["text"]
                idx = script_txt.index(txt, pos)
                if gw["lang"] != "vi":
                    spans.append({"start_char": idx, "end_char": idx + len(txt), "lang": gw["lang"]})
                pos = idx + len(txt)
            t0 = time.perf_counter()
            aligned = align_script_to_audio(
                wav_p,
                script_txt,
                lang="vi",
                language_spans=spans or None,
                model="small",
                whisper_python=whisper_python,
                hub_cache=hub_cache,
            )
            wall_sec = round(time.perf_counter() - t0, 4)
            seg_rows: list[dict[str, Any]] = []
            cursor_w = 0
            for gw in gt_list:
                tok_count = len(gw["text"].split())
                seg_words = aligned.words[cursor_w : cursor_w + tok_count]
                cursor_w += tok_count
                if not seg_words:
                    continue
                pred_s = seg_words[0].start_ms
                pred_e = seg_words[-1].end_ms
                seg_rows.append({
                    "segment": gw["text"],
                    "gt_start_ms": gw["gt_start_ms"],
                    "gt_end_ms": gw["gt_end_ms"],
                    "pred_start_ms": pred_s,
                    "pred_end_ms": pred_e,
                    "start_abs_err_ms": abs(pred_s - gw["gt_start_ms"]),
                    "end_abs_err_ms": abs(pred_e - gw["gt_end_ms"]),
                    "aligned": all(w.aligned for w in seg_words),
                })
            return {
                "name": name,
                "wall_sec": wall_sec,
                "duration_sec": round(aligned.duration_ms / 1000.0, 2),
                "matched_ratio": aligned.matched_ratio,
                "review_flags": aligned.review_flags,
                "drift": compute_long_form_drift(seg_rows),
                "segments": seg_rows,
            }

        short_align = _eval_alignment_fixture("short_mixed_vieneu", short_wav, short_script, short_gt)
        long_align = _eval_alignment_fixture("longform_drift_espeak", long_wav, long_script, long_gt)

        # Verify noisy regression clip alignment with hardened align_script_to_audio.
        reg_meta = clip_lookup["mixed_hydro_k8s__espeak-ng__snr15db"]
        reg_item: CorpusItem = reg_meta["item"]
        reg_aligned = align_script_to_audio(
            reg_meta["wav_path"],
            reg_item.script,
            lang="vi",
            language_spans=list(reg_item.language_spans),
            model="small",
            whisper_python=whisper_python,
            hub_cache=hub_cache,
        )
        small_reg_clip = next(
            c for c in model_reports["small"]["clips"] if c["key"] == "mixed_hydro_k8s__espeak-ng__snr15db"
        )

        # Emit blind human listening sheet for clean synthetic stimuli.
        listening_stimuli = [
            c for c in clips if c["condition"] == "clean"
        ]
        sheet_json, sheet_md = _emit_human_listening_protocol(out_dir, listening_stimuli)

    tts_vieneu.shutdown_warm_worker()

    report: dict[str, Any] = {
        "natural_human_corpus_available": natural_available,
        "human_listening_completed": False,
        "human_naturalness_claim": False,
        "methodology_note": METHODOLOGY_NOTE,
        "human_listening_artifacts": {
            "sheet_json": str(sheet_json),
            "sheet_md": str(sheet_md),
            "stimuli_count": len(listening_stimuli),
        },
        "engines_evaluated": {
            "tts": ["espeak-ng", "vieneu-turbo"],
            "stt_and_align": [f"faster-whisper:{tier}" for tier in WHISPER_TIERS],
        },
        "tts_audio_artifacts": {
            "repeatability": repeatability_checks,
            "clips": audio_artifacts,
        },
        "models": model_reports,
        "alignment_timing": {
            "short_mixed": {k: v for k, v in short_align.items() if k != "segments"},
            "long_form_drift": {
                **{k: v for k, v in long_align.items() if k != "segments"},
                "raw_long_dur_sec": long_dur_sec,
            },
        },
        "regression_mixed_hydro_k8s_espeak_snr15db": {
            "wave12_baseline_wer": 5.2857,
            "wave13_small_raw_wer": small_reg_clip["raw_wer"],
            "wave13_small_guarded_wer": small_reg_clip["wer"],
            "repetition_loop_detected": small_reg_clip["repetition_loop_detected"],
            "align_matched_ratio": reg_aligned.matched_ratio,
            "align_review_flags": reg_aligned.review_flags,
        },
    }
    report_path = out_dir / "report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--manifest", type=Path, default=None)
    args = parser.parse_args()
    rep = run_evaluation(args.out, manifest_path=args.manifest)
    for tier in WHISPER_TIERS:
        info = rep["models"][tier]
        print(
            f"model={tier} clean_wer={info['clean_mean_wer']} n15_wer={info['noisy_15db_mean_wer']} "
            f"n10_wer={info['noisy_10db_mean_wer']} lid_err={info['language_id_error_rate']} "
            f"rep_raw={info['repetition_hallucination_rate_raw']} rep_guard={info['repetition_hallucination_rate_guarded']} "
            f"term_pres={info['code_switching_term_preservation']} rtf={info['mean_rtf']} peak_rss={info['peak_rss_mb']}MiB"
        )
    lf = rep["alignment_timing"]["long_form_drift"]
    print(
        f"long_form_dur={lf['duration_sec']}s mae={lf['drift']['mae_ms']}ms "
        f"p95={lf['drift']['p95_ms']}ms drift={lf['drift']['start_vs_end_drift_ms']}ms "
        f"reg_wer={rep['regression_mixed_hydro_k8s_espeak_snr15db']['wave13_small_guarded_wer']}"
    )
    print(f"wrote {args.out / 'report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""W13-05: Repetition-loop suppression, alignment hardening, drift, and speech evaluation tests."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bench.eval_wave13_speech import (  # noqa: E402
    CorpusItem,
    _add_pink_noise_snr,
    _emit_human_listening_protocol,
    _term_preservation_ratio,
    compute_long_form_drift,
    compute_wer_cer,
)
from vidcraft.media import align  # noqa: E402

WHISPER_PY = Path(os.environ.get("VIDCRAFT_WHISPER_PYTHON", "/tmp/vidcraft-wave11-vieneu-python/bin/python"))
HUB_CACHE = Path(os.environ.get("VIDCRAFT_WHISPER_HUB_CACHE", "/home/kien/.cache/huggingface/hub"))


def _write_speech_wav(path: Path, segments_ms: list[tuple[int, int]], total_ms: int, sr: int = 16000) -> None:
    audio = np.zeros(sr * total_ms // 1000, dtype=np.float32)
    t = np.arange(len(audio), dtype=np.float32) / float(sr)
    for st_ms, en_ms in segments_ms:
        i0 = max(0, sr * st_ms // 1000)
        i1 = min(len(audio), sr * en_ms // 1000)
        audio[i0:i1] = 0.25 * np.sin(2.0 * np.pi * 220.0 * t[i0:i1])
    sf.write(str(path), audio, sr, subtype="PCM_16")


def test_suppress_repetition_loops_unit_and_natural_repeat_preserved():
    # <= 4 natural repeats are preserved untouched.
    natural = [
        align._AsrWord(text="rất", start_ms=i * 100, end_ms=(i + 1) * 100, probability=0.9)
        for i in range(4)
    ]
    kept, spans = align._suppress_repetition_loops(natural)
    assert len(kept) == 4
    assert spans == []

    # > 4 consecutive single-word repeats are stripped and span recorded.
    burst = [
        align._AsrWord(text="Hệ", start_ms=100, end_ms=300, probability=0.9),
        align._AsrWord(text="thống", start_ms=300, end_ms=550, probability=0.9),
        *[
            align._AsrWord(text="áp,", start_ms=600 + i * 20, end_ms=610 + i * 20, probability=0.99)
            for i in range(12)
        ],
        align._AsrWord(text="Kubernetes", start_ms=1200, end_ms=1600, probability=0.88),
    ]
    cleaned, rep_spans = align._suppress_repetition_loops(burst)
    assert [w.text for w in cleaned] == ["Hệ", "thống", "Kubernetes"]
    assert len(rep_spans) == 1
    assert rep_spans[0][0] == 600

    # Multi-word n-gram loop (> 4 exact repeats) + partial trailing token stripped.
    ngram_loop = [
        align._AsrWord(text="Xin", start_ms=0, end_ms=200, probability=0.9),
        *[
            align._AsrWord(text=tok, start_ms=500 + idx * 50, end_ms=540 + idx * 50, probability=0.8)
            for idx, tok in enumerate(["và", "đẹp"] * 5 + ["và"])
        ],
    ]
    cleaned_ng, spans_ng = align._suppress_repetition_loops(ngram_loop)
    assert [w.text for w in cleaned_ng] == ["Xin"]
    assert len(spans_ng) == 1

    # Multi-word 6-gram loop (> 4 exact repeats) stripped.
    sixgram_tokens = ["a", "b", "c", "d", "e", "f"] * 5
    sixgram_words = [
        align._AsrWord(text=tok, start_ms=idx * 20, end_ms=idx * 20 + 10, probability=0.8)
        for idx, tok in enumerate(sixgram_tokens)
    ]
    cleaned_6g, spans_6g = align._suppress_repetition_loops(sixgram_words)
    assert cleaned_6g == []
    assert len(spans_6g) == 1

    # Intra-token character repetition loop stripped.
    cleaned_txt, flagged = align.suppress_text_repetition_loops("Xin chào ლ ლ ლ ლ ლ ლ ვვვვვვვვვვ")
    assert flagged is True
    assert cleaned_txt == "Xin chào"


def test_align_simulated_whisper_hallucination_tail_and_signature_compat(tmp_path: Path, monkeypatch):
    wav = tmp_path / "hallucinated.wav"
    _write_speech_wav(wav, [(100, 900), (1000, 1500)], 4000)
    model_dir = tmp_path / "fw_model"
    model_dir.mkdir()
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")

    seen_kwargs: list[dict] = []

    class _HallucinatingModel:
        supported_languages = ["vi", "en"]

        def __init__(self, *args, **kwargs):
            pass

        def transcribe(
            self,
            audio,
            language=None,
            beam_size=5,
            temperature=0.0,
            vad_filter=True,
            word_timestamps=True,
            condition_on_previous_text=False,
            compression_ratio_threshold=2.4,
            no_speech_threshold=0.6,
            hallucination_silence_threshold=None,
        ):
            seen_kwargs.append({
                "compression_ratio_threshold": compression_ratio_threshold,
                "no_speech_threshold": no_speech_threshold,
                "hallucination_silence_threshold": hallucination_silence_threshold,
            })
            words = [
                SimpleNamespace(word="Xin", start=0.10, end=0.40, probability=0.92),
                SimpleNamespace(word="chào", start=0.40, end=0.80, probability=0.90),
                # Runaway repetition tail including a fake "Kubernetes" before/inside? Here it repeats "áp" 10x then "nhanh"
                *[
                    SimpleNamespace(word="nhanh", start=1.10 + i * 0.05, end=1.14 + i * 0.05, probability=0.99)
                    for i in range(10)
                ],
            ]
            return ([SimpleNamespace(start=0.1, end=1.6, text="Xin chào " + "nhanh " * 10, words=words)], SimpleNamespace(language="vi"))

    stub = types.ModuleType("faster_whisper")
    stub.WhisperModel = _HallucinatingModel
    monkeypatch.setitem(sys.modules, "faster_whisper", stub)

    res = align.align_script_to_audio(wav, "Xin chào nhanh", lang="vi", model=str(model_dir))
    assert seen_kwargs[0] == {
        "compression_ratio_threshold": 2.4,
        "no_speech_threshold": 0.6,
        "hallucination_silence_threshold": 1.0,
    }
    assert "REPETITION_HALLUCINATION" in res.review_flags
    # "Xin" (>500ms from loop) and "chào" remain accurately aligned; "Xin" is not flagged.
    assert res.words[0].aligned is True and res.words[0].start_ms == 100
    assert "REPETITION_HALLUCINATION" not in res.words[0].review_flags
    assert res.words[1].aligned is True and res.words[1].start_ms == 400
    assert res.words[2].aligned is False
    assert "REPETITION_HALLUCINATION" in res.words[2].review_flags

    # Verify legacy transcribe signature without new optional args does not raise TypeError.
    class _LegacyModel:
        def __init__(self, *args, **kwargs):
            pass

        def transcribe(self, audio, language=None, beam_size=5, temperature=0.0, vad_filter=True, word_timestamps=True, condition_on_previous_text=False):
            words = [SimpleNamespace(word="ლ", start=0.1 + i * 0.05, end=0.14 + i * 0.05, probability=0.9) for i in range(15)]
            return ([SimpleNamespace(start=0.1, end=1.0, text="ლ " * 15, words=words)], SimpleNamespace(language="ka"))

    stub.WhisperModel = _LegacyModel
    res_zero = align.align_script_to_audio(wav, "Xin chào", lang="vi", model=str(model_dir))
    assert res_zero.matched_ratio == 0.0
    assert "REPETITION_HALLUCINATION" in res_zero.review_flags
    assert res_zero.words[-1].end_ms <= 10


def test_long_form_drift_and_wer_cer_metrics(tmp_path: Path):
    # 9 segments: early bias +10ms, mid bias +30ms, late bias +90ms -> start_vs_end_drift_ms = 80ms.
    segs = [
        {"start_abs_err_ms": 10, "end_abs_err_ms": 10, "gt_start_ms": 0, "gt_end_ms": 500, "pred_start_ms": 10, "pred_end_ms": 510},
        {"start_abs_err_ms": 10, "end_abs_err_ms": 10, "gt_start_ms": 1000, "gt_end_ms": 1500, "pred_start_ms": 1010, "pred_end_ms": 1510},
        {"start_abs_err_ms": 10, "end_abs_err_ms": 10, "gt_start_ms": 2000, "gt_end_ms": 2500, "pred_start_ms": 2010, "pred_end_ms": 2510},
        {"start_abs_err_ms": 30, "end_abs_err_ms": 30, "gt_start_ms": 3000, "gt_end_ms": 3500, "pred_start_ms": 3030, "pred_end_ms": 3530},
        {"start_abs_err_ms": 30, "end_abs_err_ms": 30, "gt_start_ms": 4000, "gt_end_ms": 4500, "pred_start_ms": 4030, "pred_end_ms": 4530},
        {"start_abs_err_ms": 30, "end_abs_err_ms": 30, "gt_start_ms": 5000, "gt_end_ms": 5500, "pred_start_ms": 5030, "pred_end_ms": 5530},
        {"start_abs_err_ms": 90, "end_abs_err_ms": 90, "gt_start_ms": 6000, "gt_end_ms": 6500, "pred_start_ms": 6090, "pred_end_ms": 6590},
        {"start_abs_err_ms": 90, "end_abs_err_ms": 90, "gt_start_ms": 7000, "gt_end_ms": 7500, "pred_start_ms": 7090, "pred_end_ms": 7590},
        {"start_abs_err_ms": 90, "end_abs_err_ms": 90, "gt_start_ms": 8000, "gt_end_ms": 8500, "pred_start_ms": 8090, "pred_end_ms": 8590},
    ]
    drift = compute_long_form_drift(segs)
    assert drift["early_mae_ms"] == 10.0
    assert drift["mid_mae_ms"] == 30.0
    assert drift["late_mae_ms"] == 90.0
    assert drift["start_vs_end_drift_ms"] == 80.0
    assert drift["p95_ms"] == 90

    wer, cer = compute_wer_cer("Hệ thống Kubernetes API", "hệ thống kubernetes api")
    assert wer == 0.0 and cer == 0.0
    wer2, _ = compute_wer_cer("a b c d", "a x c d")
    assert wer2 == 0.25
    assert _term_preservation_ratio(("hydrograph", "API", "Kubernetes"), "đọc hydrograph qua api") == round(2 / 3, 4)

    item = CorpusItem(
        item_id="vi_test",
        category="vi_northern_lexicon",
        expected_lang="vi",
        script="Xin chào",
        spans=(("vi", "Xin chào"),),
    )
    sheet_json, sheet_md = _emit_human_listening_protocol(
        tmp_path / "listening",
        [{
            "key": "vi_test__espeak-ng__clean",
            "item": item,
            "tts_backend": "espeak-ng",
            "voice_id": "vi",
            "condition": "clean",
            "duration_sec": 1.2,
        }],
    )
    assert sheet_json.is_file() and sheet_md.is_file()
    assert "stim_001" in sheet_json.read_text(encoding="utf-8")


def _real_whisper_ready() -> bool:
    return (
        os.environ.get("VIDCRAFT_TEST_WHISPER") == "1"
        and WHISPER_PY.is_file()
        and HUB_CACHE.is_dir()
        and shutil.which("espeak-ng") is not None
    )


@pytest.mark.skipif(
    not _real_whisper_ready(),
    reason="requires VIDCRAFT_TEST_WHISPER=1 with local Whisper Python, HF hub cache, and espeak-ng",
)
def test_real_whisper_mixed_hydro_k8s_espeak_snr15db_no_repetition_blowup(tmp_path: Path):
    script = "Hệ thống dự báo thủy văn đọc đường hydrograph qua API trên cụm Kubernetes."
    clean_wav = tmp_path / "clean.wav"
    noisy_wav = tmp_path / "snr15db.wav"
    subprocess.run(["espeak-ng", "-v", "vi", "-w", str(clean_wav), script], check=True)
    _add_pink_noise_snr(clean_wav, noisy_wav, snr_db=15.0, seed=12)

    # 1. Verify raw decode + suppress_text_repetition_loops prevents WER 5.2857 blowup.
    from bench.eval_wave13_speech import _run_batch_stt

    batch = _run_batch_stt(WHISPER_PY, HUB_CACHE, "small", [{"key": "reg", "wav_path": str(noisy_wav)}], tmp_path)
    raw_hyp = batch["results"][0]["raw_hypothesis"]
    guarded_hyp, _ = align.suppress_text_repetition_loops(raw_hyp)
    wer, _ = compute_wer_cer(script, guarded_hyp)
    assert wer < 2.0, f"unexpected repetition blowup WER={wer}: {guarded_hyp!r}"

    # 2. Verify align_script_to_audio handles the regression clip cleanly and flags repetition if triggered.
    spans = [
        {"start_char": script.index("hydrograph"), "end_char": script.index("hydrograph") + 10, "lang": "en"},
        {"start_char": script.index("API"), "end_char": script.index("API") + 3, "lang": "en"},
        {"start_char": script.index("Kubernetes"), "end_char": script.index("Kubernetes") + 10, "lang": "en"},
    ]
    res = align.align_script_to_audio(
        noisy_wav,
        script,
        lang="vi",
        language_spans=spans,
        model="small",
        whisper_python=WHISPER_PY,
        hub_cache=HUB_CACHE,
    )
    assert len(res.words) == len(script.split())
    for prev, nxt in zip(res.words, res.words[1:]):
        assert nxt.start_ms >= prev.end_ms

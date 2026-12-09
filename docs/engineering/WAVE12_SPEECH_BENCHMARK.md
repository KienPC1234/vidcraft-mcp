# Wave 12 · Speech & Alignment Benchmark

## 1. VieNeu Warm Worker (`bench/bench_wave12_tts.py`)

Evidence file: `/tmp/vidcraft-wave12-evidence/tts_warm/report.json`.
Runtime: `VIDCRAFT_VIENEU_PYTHON=/tmp/vidcraft-wave11-vieneu-python/bin/python` (`vieneu==3.8.3`, `sea-g2p==0.10.0`, `onnxruntime==1.31.0`, CPU `threads=2`), model `pnnbao-ump/VieNeu-TTS-v3-Turbo` (`61b85e3d937fbbacb387714180e8182823512523`), codec `OpenMOSS-Team/MOSS-Audio-Tokenizer-Nano-ONNX` (`ceff0d0749bfb3fa2d61149794ec6feef0d1e1ae`), PCM16 mono 48,000 Hz.

| Metric | Observed Measurement |
|---|---|
| Cold synthesis latency (incl. `3.8489 s` model load + `4.3288 s` inference) | `8.425 s` |
| Warm synthesis P50 / P95 latency | `2.5399 s` / `3.1435 s` (`3.32x` speedup) |
| Peak RSS / retained idle RSS | `1,306.09 MiB` / `1,306.09 MiB` |
| Warm CPU utilization | `249.4%` |
| Determinism (cold, warm, repeats, recovered WAV) | Byte-identical SHA-256 (`7e6ea81e8a4c33e5fcfc3a41a9a4fc15c058fb322ed09b797bc3b35f9c018479`) |
| Concurrent requests (3 utterances) | All 3 succeeded sequentially on same PID (`2964848`) in `4.779 s` |
| Crash recovery (`SIGKILL` mid-session) | Auto-restarted to new PID (`2965221`) and produced identical WAV SHA-256 in `8.3374 s` |

Demo B v2 MCP synthesis (`bench/demo_wave12_education_v2.py` -> `/tmp/vidcraft-wave12-evidence/demo_b/report.json`):
- Cold first segment (`scene_1`, `6.08 s` audio): `11.2754 s` wall (RTF `1.8545`)
- Subsequent warm segments (`scene_2`, `scene_3`, `scene_4`, `scene_3` revised): `4.9171 s`, `4.5392 s`, `4.6141 s`, `4.2131 s` (mean `4.5709 s`, **`2.47x` speedup**, RTF `0.7979`–`0.8306`).

Tradeoff: Retaining the warm worker saves ~6 s per utterance by holding ~1.3 GiB RSS in memory until `VIDCRAFT_VIENEU_IDLE_SEC` (default 180 s) expires or `shutdown_warm_worker()` runs.

## 2. Multilingual Forced Alignment & Synthetic Evaluation (`bench/bench_wave12_speech.py`)

Evidence file: `/tmp/vidcraft-wave12-evidence/speech_eval/report.json`.
Corpus origin: **`synthetic_tts_only`** (`espeak-ng` and `vieneu-turbo` across Northern/Central/Southern Vietnamese phrases, English technical phrases, mixed Vietnamese-English technical sentences, clean vs 15 dB SNR additive pink noise, plus multi-segment concatenated ground-truth word/pause boundaries).
**Important caveat (`human_naturalness_claim: false`)**: STT agreement does NOT prove natural pronunciation; human listening evaluation across regional accents and natural human recordings remains open.

| Faster Whisper Model (CPU int8) | Clean Mean WER (all 6 sentences) | Matched-Clean Mean WER (3 noisy-pair sentences) | Noisy 15 dB SNR Mean WER | Delta vs Matched Clean | Clean Mean LID Error | Mean RTF | Peak RSS |
|---|---:|---:|---:|---:|---:|---:|---:|
| `tiny` | `0.8598` | `0.7631` | `0.7920` | `+0.0289` | `0.2222` | `0.2966` | `349.43 MiB` |
| `small` | `0.5680` | `0.4368` | `1.1878` | `+0.7510` | `0.3333` | `1.5557` | `846.96 MiB` |
| `medium` | `0.5726` | `0.4270` | `0.4977` | `+0.0707` | `0.3333` | `3.0907` | `2,080.44 MiB` |

- **Worst noisy failure observed**: `small` on `mixed_hydro_k8s__espeak-ng__snr15db` suffered a Whisper repetition hallucination loop yielding WER `5.2857`.
- **Word boundary timing error** (measured against known concatenated multi-segment ground-truth speech/pause intervals): `timing_mae_ms = 294.94 ms`, `max_err_ms = 1329 ms`.
- **Demo B v2 alignment (`small` on VieNeu bilingual segments)**: `matched_ratio` ranged from `0.84` to `1.00` across 5 segments (`5.17 s`–`5.92 s` per segment); targeted spoken-term revision shifted `cue_hydrograph` by `+92` frames (`734 -> 826`) and ASS karaoke word `"hydrograph"` by `+3,820 ms` (`100 ms -> 3,920 ms`).

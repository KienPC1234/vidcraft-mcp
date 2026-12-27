# Wave 13 Speech Production and Quality Evaluation

Covers `W13-06` (neural TTS warm-worker hardening) and `W13-05` (offline speech synthesis and Faster Whisper alignment stress evaluation).

## 1. Honest Disclosure of Scope

- `natural_human_corpus_available`: `false`
- `human_listening_completed`: `false`
- `human_naturalness_claim`: `false`

Formant eSpeak NG voices (`vi`, `vi-vn-x-central`, `vi-vn-x-south`, `en-US`) and VieNeu neural preset (`minh-quan`) are explicitly tagged by synthesis engine and are never relabeled as natural human speakers. Human blind listening (`human_listening_sheet.json` / `human_listening_sheet.md`, 14 stimuli exported) remains unexecuted. STT agreement (`WER`/`CER`) measures recognizability under stress, not subjective naturalness or accent authenticity.

## 2. VieNeu Warm Worker Hardening (`W13-06`)

Command: `uv run --no-sync python bench/bench_wave13_tts.py`
Artifact: `/tmp/vidcraft-wave13-evidence/bench_tts/report.json`
Model ID: `61b85e3d937fbbacb387714180e8182823512523:ceff0d0749bfb3fa2d61149794ec6feef0d1e1ae:sdk-3.8.3:ort-1.31.0`

| Scenario / Metric | Measured Value |
|---|---|
| Cold synthesis total latency | `8.8811s` (`model_load_sec: 4.1188s`, `first_inference_sec: 4.7538s`) |
| Warm synthesis latency (`use_cache: false`, `7` requests, PID `210848`) | P50 `2.4557s`, P95 `3.1404s`, mean `2.5739s` (`3.62x` vs cold) |
| Disk cache hit (`use_cache: true`) | P50 `2.944 ms` (`834.1x` vs warm P50, `3016.7x` vs cold); app job `0.0209s` |
| Resource footprint | Peak RSS `1,306.34 MiB`, retained idle RSS `1,306.34 MiB`, configured cap `3,072 MiB` |
| Concurrency (3 threads) | `all_succeeded: true`, shared PID, `4.955s` total wall time |
| Crash auto-recovery | PID `210848` -> respawned PID `218993` in `9.202s`; WAV matches cold SHA-256 |
| Mid-inference cancellation | `INTERRUPTED` in `0.16s`, `worker_terminated: true` |
| Byte determinism (VI & mixed VI-EN) | `vi_all_identical: true`, `mixed_all_identical: true` across cold, warm, concurrent, recovered, cache |

Cross-platform architecture updates (`src/vidcraft/ai/tts_vieneu.py`, `src/vidcraft/app/speech.py`):
- Replaced POSIX-only `selectors.DefaultSelector` pipe reader with cross-platform `_PipeLineReader` daemon thread + `queue.Queue`.
- Guarded `WindowsJobObject` worker wrapping, RSS recycle at cap, preset voice allow-list fail-closed guard, and `file_lock` + atomic SHA-256 `TtsDiskCache`.
- Native Windows VieNeu worker runtime remains `NOT_VERIFIED` on Wave 13 candidate SHA (tested via Linux opt-in `VIDCRAFT_TEST_VIENEU=1`).

## 3. Offline Four-Tier Alignment & STT Stress Evaluation (`W13-05`)

Command: `uv run --no-sync python bench/eval_wave13_speech.py`
Artifact: `/tmp/vidcraft-wave13-evidence/speech_eval/report.json` (29 controlled synthetic clips across clean VI N/C/S prompts, tonal pairs, EN technical, VI-EN mixed code-switching, slow/normal/fast rate variants, and 15 dB / 10 dB noise mixes).

| Model | Load (s) | Peak RSS (MiB) | Mean RTF | Guarded Mean WER | Raw Mean WER | Mean CER | VieNeu Clean WER | eSpeak Clean WER | Lang ID Error Rate | Code-Switch Term Pres. | Raw Rep Loop Rate | Guarded Rep Loop Rate |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `tiny` | 0.3000 | 358.81 | 0.2500 | 0.7753 | 1.5622 | 0.4724 | 0.6198 | 0.9053 | 0.1724 | 0.3810 | 0.2759 | 0.0000 |
| `small` | 1.1255 | 856.57 | 1.1883 | 0.5866 | 1.2959 | 0.4306 | 0.3207 | 0.8352 | 0.3448 | 0.5833 | 0.2759 | 0.0000 |
| `medium` | 3.2176 | 2278.45 | 2.6123 | 0.5992 | 1.0153 | 0.4395 | 0.2401 | 0.8768 | 0.4138 | 0.5595 | 0.2069 | 0.0000 |
| `large-v3-turbo` | 3.4171 | 2071.64 | 2.9866 | 0.4182 | 0.4182 | 0.2534 | 0.2429 | 0.7334 | 0.1724 | 0.6190 | 0.1034 | 0.0000 |

Key findings:
- **Repetition-loop suppression works deterministically**: Guards in `src/vidcraft/media/align.py` (decode thresholds + `1..8`-gram `REPETITION_HALLUCINATION` suppression) reduced repetition-loop hallucination rate from `0.1034 - 0.2759` down to `0.0000` across every tested tier. On regression case `mixed_hydro_k8s__espeak-ng__snr15db`, `WER` dropped from `5.2857` (Wave 12 raw baseline) to `1.0` (`align_matched_ratio: 0.3571`, flagged `partial_alignment`).
- **Real alignment timing drift (measured against `media/align.py`)**:
  - `short_mixed_vieneu` (`4.52s`, `wall=4.4992s`): `matched_ratio=0.80`, `mae=504.88 ms`, `rmse=649.03 ms`, `start_vs_end_drift=1054.5 ms` (`partial_alignment` flagged).
  - `longform_drift_espeak` (`64.08s`, `32` segments, `wall=20.755s`): `matched_ratio=0.75`, `mae=358.72 ms`, `rmse=664.10 ms`, `p95=1546 ms`, `start_vs_end_drift=75.1 ms` (`partial_alignment`, `low_speech_energy`).
- **Audio clipping check**: Formant `espeak-ng` showed minor sample clipping on `vi_tonal_minimal_pairs` (`2` samples) and `mixed_webgl_ffmpeg` (`1` sample); `vieneu-turbo` recorded `0` clipping across all generated clips (`true_peak_dbfs` between `-3.48` and `-1.31`).

## 4. Production Readiness Classification

- **VieNeu Warm Worker + Preset Profiles**: `VERIFIED (Linux)` for offline CPU synthesis (`minh-quan` preset, `min=3.62x` warm speedup, deterministic SHA-256).
- **Antisampling / Repetition Suppression + Forced Alignment Pipeline**: `VERIFIED` for flag-backed caption alignment (`partial_alignment` review warnings preserved rather than fabricated precision).
- **Mixed VI-EN Code-Switching Acoustic Naturalness & Accent Pronunciation**: `PARTIALLY_VERIFIED` pending human blind listening evaluation and multi-accent natural human speech corpus.

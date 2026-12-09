# Wave 12 · Release Gates

**Verdict: `CANDIDATE_WITH_LIMITATIONS`**

Wave 12 passes all Linux regression, security isolation, render parity, warm neural TTS, forced alignment, narration-driven animation, MCP job efficiency, Director post-edit QA, and production demo gates on `feat/wave12-production`. It is NOT `PUBLIC_BETA_READY` because native Windows integration on this candidate SHA, Windows AppContainer, macOS, and human listening evaluation remain unverified.

## 1. Local Linux Quality & Packaging Gates

| Gate | Command | Observed Result |
|---|---|---|
| Lockfile integrity | `uv lock --check` | Passed (`152` packages) |
| Lint (`src` + `tests` + Wave 12 `bench`) | `uv run ruff check src tests bench/bench_wave12_*.py bench/demo_wave12_*.py` | Passed (`0` errors; note pre-existing `bench/bench_decode.py` unused import left untouched) |
| Static typing | `uv run mypy src` | Passed (`194` source files, `0` issues) |
| Build sdist & wheel | `uv build` | Passed (`vidcraft_mcp-0.1.0.tar.gz`, `vidcraft_mcp-0.1.0-py3-none-any.whl`) |
| Clean-wheel isolated smoke | `uv run --isolated --no-project --with ./dist/*.whl python -c "..."` | Passed (`WHEEL_SMOKE_OK`) |
| Host diagnostics | `uv run vidcraft-doctor` | GREEN (`Python 3.14.6`, `ffmpeg` + `libass`, `node v24.21.0`, `esbuild 0.21.0`, `tailwindcss 4.3.5`, `bwrap`, `prlimit`, managed Chromium) |
| Full 4-shard Linux pytest suite | `uv run --no-sync python .github/scripts/test_shard.py {0..3} 4` | **`1,671 passed, 7 skipped, 0 failed`** (Shard 0: `452/1`, Shard 1: `436/2`, Shard 2: `404/3`, Shard 3: `379/1`) |

Skipped tests (7 justified environment/opt-in skips):
- `tests/test_batch_e.py:222`: needs system TTF to prove fontconfig resolution.
- `tests/test_gui_state.py:101`: optional `dearpygui` extra not installed.
- `tests/test_tts_vieneu.py:118`: opt-in `VIDCRAFT_TEST_VIENEU=1` guard (verified separately: `8 passed` when enabled).
- `tests/test_sandbox.py:62` & `:112`: Windows numeric-identity contract & root-only UID mapping.
- `tests/test_stt_chunks.py:166`: opt-in `VIDCRAFT_TEST_STT_CHUNKS=1` guard.
- `tests/test_wave8_streaming.py:182`: opt-in `VIDCRAFT_SLOW_TESTS=1` 30 s 1080p render.

## 2. Subsystem Gate Matrix

| Gate | Status | Verified Evidence | Open Gaps |
|---|---|---|---|
| 1. Linux Production Chromium Isolation | VERIFIED | `tests/test_wave12_isolation.py`, `bench/bench_wave12_parity.py` (`bwrap` + `prlimit` + `systemd-run` cgroup, `/proc` namespaces, hostile negative tests, zero orphans on kill/timeout) | Playwright Node driver stays a scrubbed host process outside `bwrap` |
| 2. Windows Isolation & Cross-Platform Hardening | PARTIALLY_VERIFIED | `platforms/windows.py` (`WindowsJobObject`, 64-bit ctypes `argtypes`/`restype`, `process_rss_mb`, `kill_process_tree`), fail-closed `SANDBOX_UNAVAILABLE`, `tests/test_wave12_windows_hardening.py` | No native Windows runner locally; Windows CI on candidate SHA `NOT_VERIFIED`; AppContainer not implemented |
| 3. Hybrid VCM Compositing | VERIFIED | `tests/test_wave12_hybrid_compositing.py`, Demo A, Demo D (`alpha`/`luma` mattes + feather + `src_in`, premul normalization, H2/H3/mixed GLB+footage bindings, ASS captions over overlays) | `v2-slice` does not render track mattes directly (falls back to `v1-preview`) |
| 4. Preview / Export Parity | VERIFIED | `tests/test_wave12_parity.py` (12 tests), `bench/bench_wave12_parity.py`, Demo D MAE `0.74–1.33/255` | Direct preview handles up to 2 simple VCM overlays; complex scenes route to `v1-preview` |
| 5. MCP Job Progress & Efficiency | VERIFIED | `tests/test_wave12_job_efficiency.py`, `bench/bench_wave12_jobs.py` (`147 -> 49` calls, `110 -> 17` polls = `84.55%` reduction, `25.61 ms` cancel) | Non-subscribing clients rely on bounded `wait_ms` |
| 6. Neural TTS Warm Worker | VERIFIED (Linux) | `tests/test_wave12_tts_warm_worker.py` (11 passed), `tests/test_tts_vieneu.py` (8 passed), `bench/bench_wave12_tts.py` (`3.32x` speedup), Demo B (`2.47x` speedup), byte-identical SHA-256 | Human listening evaluation pending; Windows VieNeu runtime `NOT_VERIFIED` |
| 7. Multilingual Forced Alignment & ASS Karaoke | PARTIALLY_VERIFIED | `tests/test_wave12_alignment.py` (10 passed), `bench/bench_wave12_speech.py`, Demo B (`matched_ratio` `0.84–1.00`, `timing_mae_ms=294.94` on synthetic corpus) | Natural human multi-accent speech corpus & human timing validation pending |
| 8. Narration-Driven Animation | VERIFIED | `tests/test_wave12_narration_animation.py`, Demo B v2 (spoken-term revision shifts WAV + karaoke + VCM cue `+92` frames while preserving unrelated scenes) | Requires validated alignment; never fabricates timing |
| 9. Director Post-Edit QA Loop | VERIFIED | `tests/test_wave12_director_qa_loop.py`, Demo D (`revision_plan` projected preflight incl. `image_adjust`, `post_edit_qa`, separated `attach_creative_review`) | Subjective aesthetic review relies on external agent or human |
| 10. Production Demos & Benchmarks | VERIFIED | Demo A (`36 s` 1080p), Demo B v2 (`60 s` 720p), Demo C (`45 s` 360p), Demo D (`48 s` 1080p), Benchmark A–E (`5/5` passed, `78` calls, `6` polls); visual re-audit `b95ff1d3` passed | Benchmark A–E uses deterministic scripts rather than an autonomous LLM planner |
| 11. macOS Support | NOT_VERIFIED | No macOS host tested | Entire macOS platform stays `NOT_VERIFIED` |

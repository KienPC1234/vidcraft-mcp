# Wave 12 · Task Ledger

- **Repository:** `/data/vidcraft-mcp`
- **Starting HEAD:** `39c7d5fda98df095b64ad284bf19686cf5dee945`
- **Integration Branch:** `feat/wave12-production`
- **Integration Worktree:** `/tmp/vidcraft-wave12-production`
- **Evidence Root (outside repo):** `/tmp/vidcraft-wave12-evidence`

## Baseline Verification (2026-12-09)

- `git status --short` on `master`: clean.
- `uv lock --check`: passed (152 packages).
- `uv run ruff check src tests`: passed (0 issues).
- `uv run mypy src`: passed (0 issues across 193 source files).
- `uv run pytest tests/core -q`: passed (193 tests).
- `uv run pytest -q --ignore=tests/benchmarks`: passed (exit code 0; 1,583 passed, 6 skipped, 0 failed across 1,589 tests).
- `uv build`: passed (`vidcraft_mcp-0.1.0.tar.gz`, `vidcraft_mcp-0.1.0-py3-none-any.whl`).
- `uv run vidcraft-doctor`: GREEN (Python 3.14.6, ffmpeg + libass, node v24.21.0, esbuild 0.21.0, tailwindcss 4.3.5, bwrap, prlimit, managed Chromium).
- Host cgroup v2 user scope check: `systemd-run --user --scope -p MemoryMax=512M -p TasksMax=64 -p CPUQuota=100% --quiet /bin/true` succeeded (`CGROUP_LIMITS_OK`).
- Optional local AI runtimes detected: `espeak-ng`, VieNeu venv (`/tmp/vidcraft-wave11-vieneu-python/bin/python`), Faster Whisper venv (`/home/kien/miniconda3/envs/whisper/bin/python`) with local HF hub cache (`/home/kien/.cache/huggingface/hub`).
- Platform limitation: No native Windows host/runner locally; Windows runtime behavior stays `NOT_VERIFIED` for Wave 12 candidate SHA unless executed on Windows CI.

## Task Ownership & Status

| ID | Batch | Owner | Exclusive Owned Files | Dependencies | Status |
|---|---|---|---|---|---|
| W12-01 | A | Agent A (+ Agent B wiring) | `platforms/chromium_linux.py`, `platforms/posix.py`, `platforms/__init__.py`, `render/browser_executor.py`, `render/browser_thumbnail.py`, `render/vcm_frame_fx.py`, `render/scene_runtime.py`, `app/codevideo.py`, `settings.py`, `codevideo/runtime.py`, `tests/test_wave12_isolation.py` | Baseline | VERIFIED (Linux); reviewed by `a00331c3`, bypass/cache findings fixed, 77/77 Batch A+W12-06 gate green |
| W12-02 | A | Agent A | `platforms/windows.py`, `platforms/__init__.py`, `codevideo/runtime.py`, `tests/test_wave12_windows_hardening.py` | Baseline | PARTIALLY_VERIFIED (unit/ctypes 64-bit handle tests & fail-closed verified; native Windows CI runtime `NOT_VERIFIED`) |
| W12-04 | A | Agent B | `render/codevideo_render.py`, `preview/evaluator.py`, `preview/signature.py`, `mcp/tools/preview.py`, `tests/test_wave12_parity.py`, `bench/bench_wave12_parity.py` | W12-01 contract | VERIFIED (Linux; 12/12 parity tests + `/tmp/vidcraft-wave12-evidence/bench_parity/report.json`; matte timeline cases pending W12-03) |
| W12-03 | B | Agent B | `domain/models.py`, `domain/operations.py`, `timeline/handlers/effects.py`, `timeline/handlers/validators.py`, `timeline/handlers/coordinator.py`, `render/compositing.py`, `render/compiler.py`, `render/ffmpeg_backend.py`, `render/qa.py`, `render/codevideo_render.py`, `render/lowering.py`, `preview/evaluator.py`, `preview/signature.py`, `tests/test_hybrid_vcm_render.py`, `tests/test_wave12_hybrid_compositing.py` | Batch A | VERIFIED (Linux; reviewed by `7c64e2c5`, preview matte fallback + blend/RGBA fixes applied, 53/53 hybrid/parity + 62/62 + 64/64 green) |
| W12-05 | B | Agent D | `storage/jobs.py`, `mcp/server.py`, `mcp/tools/common.py`, `mcp/tools/timeline.py`, `mcp/tools/render.py`, `tests/test_wave12_job_efficiency.py`, `bench/bench_wave12_jobs.py` | Batch A | VERIFIED (Linux; reviewed by `7c64e2c5`, dedupe/redaction fixed, 84.55% poll reduction `110->17` in `/tmp/vidcraft-wave12-evidence/job_efficiency/report.json`) |
| W12-06 | B | Agent C | `ai/base.py`, `ai/tts.py`, `ai/tts_espeak.py`, `ai/tts_vieneu.py`, `app/speech.py`, `tests/test_wave12_tts_warm_worker.py`, `bench/bench_wave12_tts.py` | Baseline | VERIFIED (Linux; 11/11 warm worker + 8/8 real VieNeu tests; `/tmp/vidcraft-wave12-evidence/tts_warm/report.json`) |
| W12-07 | C | Agent C | `media/align.py`, `media/stt.py`, `media/transcripts.py`, `render/subtitle_ass.py`, `render/subtitles.py`, `tests/test_wave12_alignment.py`, `bench/bench_wave12_speech.py` | W12-06 | VERIFIED (Linux; reviewed by `7c64e2c5`, matched-clean vs noisy benchmark fixed, `/tmp/vidcraft-wave12-evidence/speech_eval/report.json`, synthetic corpus only) |
| W12-08 | C | Agent C | `app/narration.py`, `mcp/contracts.py`, `mcp/tools/director.py`, `timeline/handlers/structure.py`, `tests/test_wave12_narration_animation.py` | W12-07 | VERIFIED (Linux; reviewed by `ecca44f8`, projection clipping + NaN + stale cue findings fixed, 23/23 tests + real E2E term revision green) |
| W12-09 | D | Agent D | `app/director_revision.py`, `mcp/contracts.py`, `mcp/tools/director.py`, `tests/test_wave12_director_qa_loop.py` | Batch B, Batch C | VERIFIED (Linux; reviewed by `6a6236de`, projected `image_adjust` + bounds + `region_diff` fixes applied, 17/17 tests + E2E two-revision MCP loop green) |
| W12-10 | E | Agent B / Agent C / Agent D | `bench/demo_wave12_product_ad.py`, `bench/demo_wave12_hybrid_vfx.py`, `bench/demo_wave12_education_v2.py`, `bench/bench_wave12_agent.py` | Batch A–D | VERIFIED (Linux; Demo A/B/C/D + Benchmark A–E `5/5` passed, external audits `46aab2e8` + `b95ff1d3` logged in `WAVE12_AGENT_BENCHMARK.md`) |
| W12-11 | E | Coordinator / Reviewer | `README.md`, `docs/STATUS.md`, `docs/engineering/WAVE12_*.md`, `docs/engineering/NEXT_ACTIONS.md`, `docs/architecture/README.md`, `skills/` | Batch A–E | VERIFIED (Linux 4-shard `1,671 passed, 7 skipped, 0 failed`; verdict `CANDIDATE_WITH_LIMITATIONS`) |

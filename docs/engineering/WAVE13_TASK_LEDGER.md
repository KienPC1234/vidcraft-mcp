# Wave 13 Task Ledger

- **Base Master HEAD**: `a4fd26c9c413ae1eda81336d7fb7f6917078a592`
- **Candidate Branch / Worktree**: `feat/wave13-production` / `/tmp/vidcraft-wave13-production`
- **Code Commits**:
  - `77a4add` - Wave 13 Batch A+B foundations (W13-01, W13-02, W13-03, W13-05, W13-06, W13-07)
  - `b8f03c4` - Wave 13 Batch C-E workflows (W13-04, W13-08, W13-09, W13-10 client tests)
  - `3f01462` - Parity, monkeypatched runner guard, and Linux browser PGID reap fixes
  - `ff0d38d` - Drain shared preview browser pool before `/proc` descendant isolation checks
- **Baseline Checks (`a4fd26c`)**:
  - `uv lock --check`: passed (`152` packages)
  - `uv run ruff check src tests`: passed (`0` errors)
  - `uv run mypy src`: passed (`194` source files, `0` issues)
  - `uv run vidcraft-doctor`: `GREEN` (`Python 3.14.6`, `ffmpeg` + `libass`, `node v24.21.0`, `esbuild 0.21.0`, `tailwindcss 4.3.5`, `bwrap`, `prlimit`, managed Chromium)
  - `uv run --no-sync pytest -q tests/core`: passed (`193` tests)
  - `uv run --no-sync pytest -q tests/test_wave12_*.py`: passed (`86` tests)

## Task Summary and Classification

| Task ID | Title | Initial Audit (`a4fd26c`) | Owner | Dependencies | Final Status |
|---|---|---|---|---|---|
| W13-01 | Production Security Closeout | PARTIALLY_IMPLEMENTED | Agent A | None | `PARTIALLY_VERIFIED` (`VERIFIED` on Linux; Windows CI `NOT_VERIFIED`, AppContainer `NOT_IMPLEMENTED`) |
| W13-02 | Fast Complex Project Preview | CONFIRMED_GAP | Agent B | W13-01 | `VERIFIED` (Linux direct paths verified; unsupported stacks stay `v1-preview`) |
| W13-03 | Incremental Production Rendering | CONFIRMED_GAP | Agent B | W13-02 | `VERIFIED` (Linux parity and speedups measured on final renderer SHA) |
| W13-04 | Real Autonomous AI Agent Benchmark | CONFIRMED_GAP | Agent C | W13-02, W13-07 | `VERIFIED` (5 live autonomous LLM categories + visual review) |
| W13-05 | Real Speech Quality Evaluation | PARTIALLY_IMPLEMENTED | Agent D | W13-06 | `PARTIALLY_VERIFIED` (4-tier Whisper synthetic stress evaluated; natural human corpus and MOS pending) |
| W13-06 | Neural TTS Production Hardening | PARTIALLY_IMPLEMENTED | Agent D | None | `PARTIALLY_VERIFIED` (`VERIFIED` on Linux; Windows runtime `NOT_VERIFIED` on candidate SHA) |
| W13-07 | Multimodal Agent Review Workflow | CONFIRMED_GAP | Agent C | W13-02 | `VERIFIED` |
| W13-08 | Programmable Creative Freedom Expansion | CONFIRMED_GAP | Agent C | W13-04 | `VERIFIED` (Tailwind hang fix + `scaffold` primitives with before/after Cat B run) |
| W13-09 | Long-Form Production Soak Tests | CONFIRMED_GAP | Agent B | W13-02, W13-03 | `VERIFIED` (598.0s 720p multi-layer soak + crash/cancel/quota/ZIP tests) |
| W13-10 | Release and Client Compatibility | PARTIALLY_IMPLEMENTED | Coordinator + Agent C | W13-01..W13-09 | `CANDIDATE_WITH_LIMITATIONS` (Linux & MCP clients verified; Windows/macOS/human MOS open) |

## Task Details

### W13-01 - Production Security Closeout
- **Base SHA**: `a4fd26c`
- **Assigned Agent**: Agent A (`b7428ab4`) + follow-up PGID reap fix (`3f01462` / `ff0d38d`)
- **Owned Files**: `src/vidcraft/platforms/chromium_linux.py`, `src/vidcraft/platforms/windows.py`, `src/vidcraft/render/browser_executor.py`, `src/vidcraft/settings.py`, `tests/test_wave13_security.py`, `tests/test_wave13_windows_security.py`, `tests/test_wave12_isolation.py`
- **Implementation**: Added `untrusted_isolation` (`VIDCRAFT_UNTRUSTED_ISOLATION`, default `ISOLATION_REQUIRED`) and `trust_tier` routing (`approved`, `draft`, `external` in `browser_executor.py`, tested in `tests/test_wave13_security.py`, while production callers default to `"approved"` after `TrustStore` verification); `make_driver_launcher` PGID/session and `prlimit` containment for the Playwright Node driver (`os_namespace_sandboxed=False` reported transparently); `userns_available()`, symlink-safe `delegated_cgroup_dir()`, and in-shim `_wait_with_rss_watchdog`; `SIGHUP`/`launcher.pid`/`browser.pgid` + `_wait_process_tree_exit` teardown on cancel; `WindowsJobObject` CPU time limit, `windows_isolation_probe()` (`appcontainer_browser_sandbox=False`), and `restrict_temp_dir_acl()`.
- **Reviewer**: Independent Security Reviewer (`1ed475a2`) - 2 MAJOR, 5 MINOR fixed.
- **Evidence**: `tests/test_wave13_security.py`, `tests/test_wave13_windows_security.py`, `tests/test_wave12_isolation.py`, `/tmp/vidcraft-wave13-evidence/security/report.json`.

### W13-02 - Fast Complex Project Preview
- **Base SHA**: `a4fd26c`
- **Assigned Agent**: Agent B (`21100c71`) + follow-up normal-alpha parity fix (`3f01462`)
- **Owned Files**: `src/vidcraft/render/codevideo_render.py`, `src/vidcraft/render/plan_to_slice.py`, `src/vidcraft/render/executor_v2_video.py`, `src/vidcraft/preview/evaluator.py`, `src/vidcraft/preview/signature.py`, `tests/test_wave13_fast_preview.py`, `bench/bench_wave13_preview.py`
- **Implementation**: Bounded LRU thread-safe `BrowserExecutor` pool (max 3, TTL 60s, `TrustStore` check on every render, `SandboxProfile` in pool key), `image_slot`/`video_slot` in `capture_overlay_frame`, promoted `MatteRef` (`alpha`, `alpha_inv`, `luma`, `luma_inv`, `src_in`, `feather_px` for images and luma videos), static `flip`, timed ASS static + `\kf` karaoke captions (`write_ass` + FFmpeg `ass`), up to 6 simultaneous VCM layers (`FRAME_SIGNATURE_VERSION="preview-frame/4"`), exact Pillow `normal` alpha compositing, and explicit `v1-preview` routing for unsupported cases.
- **Reviewer**: Independent Render Reviewer (`2745ce1b`) - 1 MAJOR, 6 MINOR fixed.
- **Evidence**: `tests/test_wave13_fast_preview.py`, `tests/test_wave6_v2parity.py`, `/tmp/vidcraft-wave13-evidence/bench_preview/report.json`.

### W13-03 - Incremental Production Rendering
- **Base SHA**: `a4fd26c`
- **Assigned Agent**: Agent B (`21100c71`) + follow-up VCM chunk timebase and stubbed-runner guard (`3f01462`)
- **Owned Files**: `src/vidcraft/render/incremental.py`, `src/vidcraft/render/ffmpeg_backend.py`, `src/vidcraft/render/cache_keys.py`, `tests/test_wave13_incremental_render.py`, `bench/bench_wave13_incremental.py`
- **Implementation**: Content-addressed chunk keys (`INCREMENTAL_CHUNK_VERSION="inc-chunk/1"`, `AUDIO_BED_VERSION="inc-audio/1"`), post-xfade chunk boundaries keeping dynamic motion / non-VCM video overlays / video mattes unsplit, per-chunk `argb` detection, QTRLE timebase normalization (`fps=plan_fps,format=...`) for chunked VCM overlays, stubbed `_run_graph`/`_run` fallback guard, `-bf 0 -video_track_timescale 90000` chunk encode + `-f concat -c:v copy` mux, atomic SHA-256 + `ffprobe` validation, and LRU quota eviction.
- **Reviewer**: Independent Render Reviewer (`2745ce1b`).
- **Evidence**: `tests/test_wave13_incremental_render.py`, `tests/test_wave11_render_parity.py`, `tests/test_wave2_backend.py`, `/tmp/vidcraft-wave13-evidence/bench_incremental/report.json`.

### W13-04 - Real Autonomous AI Agent Benchmark
- **Base SHA**: `77a4add`
- **Assigned Agent**: Agent C (`7f4064a1`) + 5 `autonomous_video_agent` runs (`97b02a91`, `e4ecd763`, `bfd69cf4`, `4eea81e2`, `4fdab61e`)
- **Owned Files**: `bench/mcp_trace_proxy.py`, `bench/mcp_call_client.py`, `bench/eval_wave13_rubric.py`, `bench/eval_wave13_autonomous.py`, `tests/test_wave13_review_evidence.py`
- **Implementation**: Live stdio MCP trace proxy recording every JSON-RPC call, notification, error, and peak RSS; five unfamiliar briefs across Categories A-E; oracle isolated outside `VIDCRAFT_ALLOWED_ROOTS` (`/tmp/vidcraft-wave13-evidence/autonomous_eval_oracle/`); Category E resolved 5/5 seeded defects autonomously.
- **Reviewer**: Independent Visual & Trace Reviewer (`0b1880ce`) and Workflow Reviewer (`ccd45619`).
- **Evidence**: `/tmp/vidcraft-wave13-evidence/autonomous_eval/report.json`, `/tmp/vidcraft-wave13-evidence/autonomous_eval/visual_review.json`.

### W13-05 - Real Speech Quality Evaluation
- **Base SHA**: `a4fd26c`
- **Assigned Agent**: Agent D (`b24d38b3`)
- **Owned Files**: `src/vidcraft/media/align.py`, `bench/eval_wave13_speech.py`, `tests/test_wave13_speech_eval.py`
- **Implementation**: Signature-guarded `compression_ratio_threshold=2.4`, `no_speech_threshold=0.6`, `hallucination_silence_threshold=1.0`, 1..8-gram repetition suppression (`REPETITION_HALLUCINATION`), symlink-preserving `_resolve_whisper_python`, and 4-tier offline evaluation (`tiny`, `small`, `medium`, `large-v3-turbo`) across 29 synthetic clips + drift checks + human blind listening sheet export.
- **Reviewer**: Independent Speech Reviewer (`ad5b1644`).
- **Evidence**: `/tmp/vidcraft-wave13-evidence/speech_eval/report.json`, `tests/test_wave13_speech_eval.py`.

### W13-06 - Neural TTS Production Hardening
- **Base SHA**: `a4fd26c`
- **Assigned Agent**: Agent D (`b24d38b3`)
- **Owned Files**: `src/vidcraft/ai/tts_vieneu.py`, `src/vidcraft/app/speech.py`, `tests/test_wave13_tts_hardening.py`, `bench/bench_wave13_tts.py`
- **Implementation**: Cross-platform `_PipeLineReader` daemon thread + `Queue`, guarded `WindowsJobObject` containment, 3072 MiB RSS worker recycle, preset voice allow-list enforcement, `file_lock` + atomic SHA-256 `TtsDiskCache`.
- **Reviewer**: Independent Speech Reviewer (`ad5b1644`).
- **Evidence**: `/tmp/vidcraft-wave13-evidence/bench_tts/report.json`, `tests/test_wave13_tts_hardening.py`, `tests/test_wave12_tts_warm_worker.py`.

### W13-07 - Multimodal Agent Review Workflow
- **Base SHA**: `a4fd26c`
- **Assigned Agent**: Agent C (`7f4064a1`)
- **Owned Files**: `src/vidcraft/app/review_evidence.py`, `src/vidcraft/mcp/contracts.py`, `src/vidcraft/mcp/tools/director.py`, `tests/test_wave13_review_evidence.py`
- **Implementation**: Added `director(action="inspect_evidence")` returning auto/targeted keyframes, `previous_revision` visual diff (`mae` + `changed_bbox`), bounded <=60s PCM16 audio diagnostics (integrated LUFS, true peak dBTP, clipping samples, silence intervals, caption-audio coverage), and structured `EvidenceFinding` objects.
- **Reviewer**: Independent Workflow Reviewer (`ccd45619`).
- **Evidence**: `tests/test_wave13_review_evidence.py`, Category D & E MCP traces.

### W13-08 - Programmable Creative Freedom Expansion
- **Base SHA**: `77a4add`
- **Assigned Agent**: Agent C (`7f4064a1`)
- **Owned Files**: `src/vidcraft/codevideo/worker/toolchain.py`, `src/vidcraft/codevideo/worker/compiler.py`, `src/vidcraft/codevideo/build.py`, `src/vidcraft/codevideo/primitives.py`, `src/vidcraft/mcp/contracts.py`, `src/vidcraft/mcp/tools/codevideo.py`, `tests/test_wave13_creative_primitives.py`, `tests/test_wave2_vcm_audit.py`
- **Implementation**: Eliminated root cause of 30s+ `NEEDS_EXTRA` failures seen in W13-04 Cat B/C/D (`tailwindcss --version` probe hang solved via `stdin=DEVNULL` and skipping Tailwind unless `.css` styles exist; skipped `.d.ts` files during pack/compile), and added `codevideo(action="scaffold")` generating manifest + TSX + `vidcraft_primitives.{js,d.ts}` starter compositions.
- **Reviewer**: Independent Workflow Reviewer (`ccd45619`).
- **Evidence**: `/tmp/vidcraft-wave13-evidence/creative_before_after/comparison.json`, `tests/test_wave13_creative_primitives.py`.

### W13-09 - Long-Form Production Soak Tests
- **Base SHA**: `b8f03c4`
- **Assigned Agent**: Agent B
- **Owned Files**: `bench/soak_wave13_longform.py`, `tests/test_wave13_soak.py`
- **Implementation**: 598.0s (14,400 authored / 14,352 post-xfade frames, 1280x720, 24 fps) multi-layer CFR+VFR+VCM+GLB+ASS+ducking soak + mid-edit incremental rebuild + random-access & concurrent preview + mid-encode/mid-mux cancellation + corrupt chunk purge/recovery + disk quota eviction + editable ZIP reopen.
- **Evidence**: `/tmp/vidcraft-wave13-evidence/soak_longform/report.json`, `tests/test_wave13_soak.py`.

### W13-10 - Release and Client Compatibility
- **Base SHA**: `ff0d38d`
- **Assigned Agent**: Coordinator + Agent C
- **Owned Files**: `tests/test_wave13_mcp_clients.py`, `README.md`, `docs/STATUS.md`, `docs/architecture/README.md`, `docs/engineering/NEXT_ACTIONS.md`, `skills/vidcraft-code-video/references/vcm-contract.md`, `docs/engineering/WAVE13_*.md`
- **Implementation**: Real MCP stdio client matrix (`mcp.ClientSession`, `fastmcp.Client`, raw JSON-RPC 2.0 NDJSON, isolated `codex-cli 0.174.0`), full 4-shard Linux + opt-in speech verification (`ff0d38d`), clean wheel build/smoke, `vidcraft-doctor`, and release docs.
- **Reviewer**: Independent Architecture and Release Gate Reviewer.
- **Evidence**: `/tmp/vidcraft-wave13-evidence/mcp_clients/report.json`, CI shard logs on `ff0d38d` and `3f01462`.

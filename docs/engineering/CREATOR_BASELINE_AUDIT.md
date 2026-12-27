# VidCraft Creator Experience Baseline Audit (Phase P00)

## 1. Executive Summary

VidCraft-MCP on `feat/wave13-production` (`164bba5`, fast-forward descendant of `master` `a4fd26c`) is a feature-rich, transactional, local-first editing engine (`65,328` LOC across `src/vidcraft/`, `52` timeline operations, `22` effect definitions with `19` tested, `42` MCP tools, `23` CLI commands). However, its creator and developer ergonomics lag behind its engine depth: `tools/list` emits `64,017` bytes of tool definitions, `README.md` and `vidcraft demo` reflect low-level engine internals rather than creator outcomes, there is no `vidcraft setup` command, no Web review Studio, and flagship creator workflows (Podcast-to-Shorts, Transcript Editing, Creative Automation) exist only as disconnected primitives.

---

## 2. Baseline Commit and Wave 12 vs Wave 13 Differences

- **Master HEAD**: `a4fd26c`
- **Development Baseline Branch**: `feat/wave13-production` (`164bba5`, `0` commits on `master` not in `feat/wave13-production`, `5` commits ahead of `master`: `77a4add`, `b8f03c4`, `3f01462`, `ff0d38d`, `164bba5`).
- **Working Branch**: `feat/creator-experience-p00` (branched cleanly from `164bba5`).
- **Diff Summary (`master..feat/wave13-production`)**: `59` files changed, `+17,666` / `-550` lines.

| Wave 13 Addition | Key Files | Verified Status (`164bba5`) |
|---|---|---|
| Production Security Closeout (`W13-01`) | `platforms/chromium_linux.py`, `platforms/windows.py`, `render/browser_executor.py`, `settings.py` | Verified on Linux (`bwrap`/`prlimit`/cgroup/RSS watchdog); Windows CI not run on Wave 13 SHA, AppContainer `NOT_IMPLEMENTED` |
| Fast Complex Preview (`W13-02`) | `preview/evaluator.py`, `preview/signature.py`, `render/plan_to_slice.py`, `render/executor_v2_video.py` | Verified on Linux (`33/33` focused Wave 13 tests passed in P00); `blend != normal` and `>6` VCM stay `v1-preview` |
| Incremental Production Rendering (`W13-03`) | `render/incremental.py`, `render/cache_keys.py`, `render/ffmpeg_backend.py` | Verified on Linux (`test_wave13_incremental_render.py` passed in P00) |
| Autonomous Agent Benchmark (`W13-04`) | `bench/eval_wave13_autonomous.py`, `bench/mcp_trace_proxy.py`, `bench/mcp_call_client.py` | Verified in Wave 13 Linux run; P00 reuses `mcp` client patterns |
| Speech Eval & Alignment (`W13-05`) | `media/align.py`, `bench/eval_wave13_speech.py` | Synthetic 4-tier Whisper stress verified; human natural speech corpus `NOT_VERIFIED` |
| Neural TTS Warm Worker (`W13-06`) | `ai/tts_vieneu.py`, `app/speech.py`, `bench/bench_wave13_tts.py` | Verified on Linux; Windows runtime `NOT_VERIFIED` |
| Multimodal Review Evidence (`W13-07`) | `app/review_evidence.py`, `mcp/tools/director.py` | Verified (`test_wave13_review_evidence.py` passed in P00) |
| Creative Primitives & Scaffold (`W13-08`) | `codevideo/primitives.py`, `mcp/tools/codevideo.py`, `codevideo/worker/toolchain.py` | Verified (Tailwind probe fix + `scaffold` action) |
| Long-Form Soak (`W13-09`) | `bench/soak_wave13_longform.py`, `tests/test_wave13_soak.py` | Verified in Wave 13 Linux run |
| Client Compatibility (`W13-10`) | `tests/test_wave13_mcp_clients.py` | Verified in P00 (`mcp.ClientSession`, `fastmcp.Client`, raw NDJSON) |

---

## 3. Product Maturity Assessment

- **Engine Core (`timeline`, `storage`, `render`, `qa`, `codevideo`)**: Mature, deterministic, and well-tested on Linux (`Verified finding`).
- **Creator Onboarding & Presentation (`README`, `cli.py`, `setup`)**: Early engineering-preview stage; manual JSON MCP setup and 3-color demo (`Verified finding`).
- **Agent Ergonomics (MCP surface, Skills)**: High capability but high token/call overhead (`42` tools, `64,017` bytes, `19` calls for a simple 2-clip export) (`Verified finding`).
- **Interactive Creator Review**: Headless PNG transport exists (`preview-serve`), visual Web Studio UI does not exist (`Verified finding`).
- **High-Level Creator Workflows**: Building blocks exist (`align`, `stt_chunks`, `detect`, `motion_track`, `scan`, `primitives`), end-to-end creator orchestration does not exist (`Verified finding`).

---

## 4. Architecture Findings

| ID | Severity | Evidence Type | Finding & Concrete Evidence |
|---|---|---|---|
| `ARCH-01` | `P1` | `Verified finding` | **Circular package imports violate layering.** AST analysis shows `11` subpackage 2-cycles: `('domain', 'render')`, `('app', 'mcp')`, `('settings', 'storage')`, `('config', 'settings')`, `('ai', 'media')`, `('media', 'render')`, `('app', 'providers')`, `('app', 'render')`, `('app', 'codevideo')`, `('app', 'media')`, `('codevideo', 'render')`, plus `4` module 2-cycles (`vidcraft.ai` <-> `registry`, `ai.base` <-> `ai.tts`, `media.stt` <-> `stt_chunks`, `codevideo_render` <-> `model_slots`). Specifically, `src/vidcraft/domain/edit_plan.py:215,783` imports `vidcraft.render.transitions` and `vidcraft.render.captions`; `src/vidcraft/app/review_evidence.py:31-34` imports `vidcraft.mcp.contracts` and `vidcraft.mcp.tools.*`. |
| `ARCH-02` | `P1` | `Verified finding` | **Silent corrupt-media ingest.** In `src/vidcraft/app/assets.py:452-457,482-485`, `ingest_local()` catches probe exceptions and records `meta["probe_error"]` while copying the corrupt file into `source/` and returning `ok: True` (reproduced in `tests/test_creator_p00_baseline.py::test_p00_failure_workflows_preserve_integrity` with `corrupt_media.mp4`). |
| `ARCH-03` | `P2` | `Verified finding` | **Oversized monolithic modules.** Four render/media modules exceed 2,000 LOC: `src/vidcraft/render/codevideo_render.py` (`3,215`L), `src/vidcraft/render/ffmpeg_backend.py` (`3,130`L), `src/vidcraft/render/executor_v2_video.py` (`2,452`L), `src/vidcraft/render/browser_executor.py` (`2,038`L), plus `ai/tts_vieneu.py` (`1,675`L), `render/lowering.py` (`1,384`L), `media/align.py` (`1,266`L), `providers/service.py` (`1,224`L), `app/review_evidence.py` (`1,214`L). |
| `ARCH-04` | `P2` | `Verified finding` | **Duplicated YAML resource trees.** `presets/effects.yaml` (`8,691`B) and `presets/formats.yaml` (`2,625`B) are byte-identical (`diff -q` exit `0`) to `src/vidcraft/resources/effects.yaml` and `src/vidcraft/resources/formats.yaml`. `effects/registry.py` and `app/projects.py` check both locations, creating drift risk if only one copy is edited. |
| `ARCH-05` | `P2` | `Verified finding` | **Duplicated FFmpeg/diagnostic probing.** `src/vidcraft/cli.py:32-45` (`doctor_cmd`) reimplements FFmpeg `libass` filter probing instead of reusing `src/vidcraft/config/diagnostics.py:38-81` (`ffmpeg_caps`). |
| `ARCH-06` | `P3` | `Verified finding` | **Missing MCP tool docstring.** `src/vidcraft/mcp/server.py:246` (`effect_inspect`) has `0` description bytes (`""`), unlike the other `41` tools. |
| `ARCH-07` | `P1` | `Code-based inference` | **Platform parity gaps on Windows/macOS.** `src/vidcraft/platforms/windows.py` (`498`L) lacks AppContainer (`appcontainer_browser_sandbox=False` in Wave 13 report) and has not been CI-verified on Wave 13 SHA `164bba5`; `src/vidcraft/platforms/macos.py` (`14`L) is a minimal stub (`NOT_VERIFIED`). |

---

## 5. MCP Surface Audit

Measured live via `fastmcp.Client(mcp)` and `mcp.ClientSession` over stdio (`bench/bench_creator_baseline.py` + AST scan of `src/vidcraft/mcp/server.py`):

- **Total exposed tools**: `42` (plus `2` resource templates `vidcraft://frames/...`, `vidcraft://jobs/...`; `0` static resources).
- **Total `tools/list` JSON footprint**: `64,017` bytes (`40,456` bytes input schemas + `13,063` bytes descriptions + tool wrappers).
- **Largest schema payloads**:

| Tool | Input Schema (B) | Description (B) | Total Payload (B) | Note |
|---|---|---|---|---|
| `director` | `7,553` | `803` | `8,604` | 7 unrelated actions multiplexed into one flat model (`DirectorIn`) |
| `speech_synthesize` | `4,052` | `240` | `4,548` | Deeply nested `TtsRequest` + `VoiceProfile` + `VoiceProfileScript` |
| `transcript_transcribe` | `3,363` | `710` | `4,344` | `Hotword`, `SttSourceRange`, VAD/engine knobs |
| `asset_provider` | `2,253` | `1,234` | `3,758` | 6 actions + policy/quota/search fields |
| `render_export` | `1,249` | `1,658` | `3,192` | 19 flat kwargs mirroring `DeliveryIn` |
| `codevideo` | `2,156` | `667` | `3,070` | 9 actions (`validate`..`scaffold`) |
| `preview` | `1,683` | `589` | `2,514` | Frame/session/stats/cache actions |
| `thumbnail` | `1,696` | `363` | `2,301` | Pillow + HTML/TSX + variants |
| `project_maintain` | `1,639` | `306` | `2,200` | 9 unrelated maintenance actions |

- **Additional MCP findings**:
  - `MCP-01` (`P0`, `Verified finding`): **High call & discovery friction.** `PatchIn.ops` is `list[dict]`, hiding all `52` operation schemas behind `op_catalog` + `op_inspect`. Even a trivial 2-clip + export flow took `19` MCP calls in `bench_creator_baseline.py`.
  - `MCP-02` (`P1`, `Verified finding`): **Tool surface overlaps.** Asset search/acquire spans `asset_provider` and `director` (`plan_assets`/`acquire_assets`); QA spans `qa_inspect`, `render_compile`, `project_maintain(health)`, `director(post_edit_qa)`, `director(revision_plan)`; visual inspection spans `preview`, `render_storyboard`, `footage_storyboard`, `footage_inspect`, `director(inspect_evidence)`.
  - `MCP-03` (`P2`, `Verified finding`): **Skills fragmentation.** `skills/` contains `9` separate packages (`223` lines, `12,094` bytes) with no single primary entry skill routing simple vs specialist tasks.
  - `MCP-04` (`P2`, `Verified finding`): **Async job polling.** `job_get(..., wait_ms=15000)` mitigates tight polling (per Wave 12/13 design), but agents must explicitly track `project_id` + `revision` + `job_id` + `review_token` across turns.

---

## 6. User Journey Audit (12 Creator Workflows)

| # | Workflow | Prerequisites | User Steps / MCP Calls | Manual Intervention | Failure Points & Existing Recovery | Missing UX & Proposed Simplification |
|---|---|---|---|---|---|---|
| 1 | Fresh installation | Python 3.11+, `uv`, FFmpeg (`libass`), optional Node/esbuild/Tailwind/Chromium | `uv sync`, `vidcraft-doctor`, edit client JSON | Hand-edit MCP JSON, install Node/Playwright separately | Missing FFmpeg/libass fails `doctor` with no fix command | Missing `vidcraft setup` with profiles (`Basic`/`Creator`/`Studio`), safe MCP merge, remediation hints (P02) |
| 2 | First demo | Working FFmpeg + `uv` | `vidcraft demo` | Manually locate output MP4 path | Fails if workspace not writable | Produces 3 solid colors only; needs offline story demo with captions/audio/motion + reopen guide (P01) |
| 3 | Import two clips | Running MCP client, `VIDCRAFT_ALLOWED_ROOTS` | `project_create` -> `asset_ingest` x2 -> `timeline_patch` (dry_run + commit) | Must configure `ALLOWED_ROOTS` if clips live outside workspace | `POLICY` if outside roots; corrupt MP4 silently accepted with `probe_error` | Need `video_create` / `video_edit` single-call setup + fail-fast corrupt media ingest (P02, P03) |
| 4 | Add Vietnamese captions | FFmpeg built with `libass`, Vietnamese-capable font | `op_inspect` -> `timeline_patch(add_text/import_srt)` (dry_run + commit) | Pick `style_id` and coordinates manually | Only 2 ASS base styles; overflow not checked before render | Need caption presets, safe-zone wrapping, Vietnamese font fallback, Creative QA overflow check (P04, P09) |
| 5 | Edit by transcript | Optional `stt` extra + fetched Whisper weights | `transcript_transcribe` -> `job_get` -> `footage_search` -> manual `split_at`/`ripple_delete` | Agent/user must translate timestamps to clip frames manually | No direct transcript-to-timeline cut mapper; Whisper drift on noisy audio | Need `delete_by_transcript`, filler/repeat detector, synced caption retiming (P06) |
| 6 | Preview | Committed project revision | `preview(action="frame")` or `render_preview` + `job_get` | Read PNG URI or open local `.mp4` externally | `preview` is single-frame only; `preview-serve` has no web UI | Need Studio Web UI player with audio, timeline, seek, frame step (P05) |
| 7 | Change previous edit | Latest `revision` | `timeline_get` -> `timeline_patch(dry_run=true)` -> `timeline_patch(dry_run=false)` | Must pass exact `base_revision` and fresh `request_id` | `CONFLICT` on stale revision, `IDEMPOTENCY_CONFLICT` on reused `request_id` | Need session context tracking active project/revision in Simple Mode + visual comments in Studio (P03, P05) |
| 8 | Undo | Prior revision number | `timeline_history(list)` -> `timeline_history(revert, revision=...)` | Look up target revision integer | Legacy snapshots without asset history warn about image edits | Need `video_undo` Simple Mode tool + visual revision picker in Studio (P03, P05) |
| 9 | Export | QA-clean timeline | `qa_inspect(strict=true)` -> `render_export(review_token=...)` -> `job_get` | Must match `strict`/`commercial`/`allow_fallbacks` between QA and export | `CONFLICT` or `PREFLIGHT` mismatch blocks export | Need unified `video_export` orchestrating QA + export + progress (P03, P09) |
| 10 | Podcast to Shorts | Optional `stt` + `vision` (YOLO) weights | `transcript_transcribe` -> `footage_analyze` -> `footage_detect` -> `retarget` -> manual cuts/crops | No automated segmentation/scoring/reframe pipeline | Subject loss or mid-sentence cuts if scripted manually | Need dedicated non-destructive Podcast-to-Shorts + smooth reframe pipeline (P07) |
| 11 | Motion graphics | Managed Chromium + Node/esbuild (+ Tailwind) | `codevideo(scaffold)` -> `codevideo(build)` -> CLI `vidcraft codevideo trust` -> `timeline_patch(add_vcm_clip)` | Manual CLI trust approval required for custom `.vcm` | `NEEDS_EXTRA` if Node/Chromium absent; high multi-tool friction | Need offline non-browser graphic presets + bundled trusted motion presets (P08) |
| 12 | Editable project handoff | Clean project | `project_maintain(action="package")` -> extract ZIP -> `project_maintain(action="relink")` | Relink external link-mode media manually in target workspace | Missing media breaks render until relinked | Need structured missing-media/delivery report, variants, selective sync (P10) |

---

## 7. Installation and Dependency Findings

- **Core dependencies (`11` in `pyproject.toml`)**: `fastmcp`, `pydantic`, `pyyaml`, `pillow`, `click`, `python-dotenv`, `tomli-w`, `ffmpeg-python`, `opencv-python-headless`, `numpy`, `soundfile`.
- **Optional extras (`9` groups, `152` total locked packages in `uv.lock`)**: `settings`, `gui`, `image-large`, `codevideo-render`, `audio-ai`, `stt`, `text-ai`, `vision`, `interop`.
- **CLI surface (`23` commands)**: `vidcraft doctor` passes `GREEN` on this Linux host (`Python 3.14.6`, `ffmpeg 8.0.1` `libass=True`, `node v24.21.0`, `esbuild 0.21.0`, `tailwindcss 4.3.5`, `bwrap`, `prlimit`, `3` configured fonts). However, `vidcraft setup` is absent (`P0`, `Verified finding`), and `dearpygui` (`extra gui`) is optional/absent by default.

---

## 8. Performance Findings (Measured P00 Baseline)

Measured via `bench/bench_creator_baseline.py --samples 3` over live MCP stdio (`640x360`, 30fps, 2 x 2.0s clips exported to `1920x1080` `youtube_landscape`, cold workspace then warm cache):
- **Hardware / Env**: `Intel(R) Xeon(R) CPU E5-2690 v4 @ 2.60GHz` (`28` cores), `NVIDIA GeForce RTX 4070 SUPER (12282 MiB)`, `20,330.8 MiB` available RAM, `Linux 7.0.0-48-generic`, `Python 3.14.6`, `FFmpeg 8.0.1` (`libass=True`), git commit `164bba5`.

| Metric | Median (ms) | Min (ms) | Max (ms) | Notes |
|---|---|---|---|---|
| `server_startup_ms` | `1236.93` | `1198.07` | `1238.01` | Subprocess Python import + FastMCP stdio handshake |
| `mcp_tool_discovery_ms` | `261.90` | `260.50` | `265.27` | `list_tools()` returning 42 tools (`64,017` bytes) |
| `project_create_ms` | `52.66` | `50.38` | `132.57` | Portable folder + SQLite registry |
| `asset_ingest_ms` | `490.77` | `471.01` | `502.50` | 2 clips copy + sha256 + ffprobe + thumbs/waves |
| `timeline_dry_run_ms` | `20.56` | `17.91` | `21.19` | Validated dry-run `timeline_patch` |
| `timeline_commit_ms` | `6.92` | `6.76` | `12.66` | Atomic commit + revision snapshot |
| `frame_preview_cold_ms` | `476.20` | `464.53` | `530.81` | First V2 direct frame render |
| `frame_preview_warm_ms` | `12.63` | `12.54` | `14.84` | Content-addressed cache hit (`37.7x` speedup) |
| `render_preview_cold_ms` | `3617.79` | `3600.43` | `3650.96` | V1 preview encode (`1080p crf 30 veryfast`) + `job_get` |
| `render_preview_warm_ms` | `84.34` | `83.95` | `87.02` | Cache signature shortcut (`42.9x` speedup) |
| `render_export_cold_ms` | `3661.52` | `3631.77` | `3665.25` | V1 export encode (`1080p crf 18 veryfast`) + `job_get` |
| `render_export_warm_ms` | `85.22` | `83.56` | `86.06` | Cache signature shortcut (`43.0x` speedup) |
| `caption_edit_to_preview_ms` | `717.89` | `716.49` | `719.77` | `dry_run` + `commit` + `preview(frame)` with Vietnamese ASS |
| `mcp_calls_count_median` | `19` calls | - | - | `failure_rate_max`: `0.0` |
| Peak RSS (`client` / `child`) | `101.67` MiB / `1067.9` MiB | - | - | `RUSAGE_SELF` / `RUSAGE_CHILDREN` (includes FFmpeg children) |

- **Observation (`Verified finding`)**: Server cold startup (`1.24s`) plus `tools/list` (`64 KB`) dominates short interactions, while warm preview/export cache hits (`12.6 ms` / `85 ms`) are already sub-100 ms.

---

## 9. Feature Gaps, Technical Debt & Prioritized Recommendations

| Priority | ID | Item | Evidence Type | Target Phase |
|---|---|---|---|---|
| `P0` | `REC-01` | Add `vidcraft setup` with profiles (`Basic`/`Creator`/`Studio`), safe MCP JSON merge + backup, and actionable `doctor` fixes | `Verified finding` | `P02` |
| `P0` | `REC-02` | Add `Simple Mode` (`7-10` high-level MCP tools + session context) while preserving `Full Mode` (`42` tools) | `Verified finding` | `P03` |
| `P1` | `REC-03` | Rewrite `README.md` product-first, add `Creator Guide`, 20 prompts, 5 showcases, and upgrade `vidcraft demo` | `Verified finding` | `P01` |
| `P1` | `REC-04` | Fix `ingest_local()` silent `probe_error` acceptance on corrupt/empty media (fail fast with `MEDIA`) | `Verified finding` | `P02` / `P03` |
| `P1` | `REC-05` | Build versioned Template Engine, 10 creator templates, Vietnamese safe-zone captions, and persistent `BrandKit` | `Verified finding` | `P04` |
| `P1` | `REC-06` | Build local dark-theme Studio Web UI (`vidcraft studio`) over `PreviewTransport` with player, timeline, and frame comments | `Verified finding` | `P05` |
| `P1` | `REC-07` | Decouple `domain/edit_plan.py -> render/*` and `app/review_evidence.py -> mcp/*` circular dependencies | `Verified finding` | `P03` / `P04` |
| `P1` | `REC-08` | Implement Transcript Editing (`delete_by_transcript`, VI/EN fillers, natural-pause silence cleanup, caption retiming) | `Verified finding` | `P06` |
| `P1` | `REC-09` | Implement Podcast-to-Shorts + smooth Auto Reframe pipeline | `Verified finding` | `P07` |
| `P1` | `REC-10` | Add deterministic Creative QA (`caption_overflow`, `face_obstruction`, safe zones) distinct from Technical QA | `Verified finding` | `P09` |
| `P1` | `REC-11` | Run native Windows CI verification on Wave 13+ commits and conduct real human Vietnamese speech evaluation | `Verified finding` | `P11` |
| `P2` | `REC-12` | Deduplicate `presets/*.yaml` vs `src/vidcraft/resources/*.yaml` and `cli.py:doctor_cmd` vs `config/diagnostics.py` | `Verified finding` | `P02` / `P04` |
| `P2` | `REC-13` | Build Creative Automation (auto B-roll, beat sync, ducking, offline motion graphic presets) | `Verified finding` | `P08` |
| `P2` | `REC-14` | Add independent project variants, visual/timeline diff, selective caption sync, and TikTok/Shorts/Reels profiles | `Verified finding` | `P10` |
| `P3` | `REC-15` | Add docstring to `effect_inspect` (`mcp/server.py:246`) and consider splitting >2,000-line render modules incrementally | `Verified finding` | `P03` / `P09` |

*Hypothesis requiring measurement*: Moving from 42-tool Full Mode (`64,017` bytes) to a 9-tool Simple Mode in `P03` will reduce `tools/list` context payload by >65% and reduce the 2-clip baseline workflow from `19` MCP calls to `<= 8` calls.

---

## 9.1 Technical Debt Register (Added in P00.1)

| ID | Category | Evidence | Actual Impact | Priority | Target Phase | Proposed Incremental Solution | Regression Risks |
|---|---|---|---|---|---|---|---|
| `TD-01` | Layer boundary & package cycles (`app -> mcp` Resolved in `P03`) | Previously `domain/edit_plan.py` imported `render` and `app/review_evidence.py` imported `mcp.contracts`/`mcp.tools.*`. **Resolved `app -> mcp` cycle in `P03`**: shared preview/QA/review helpers moved to `app/execution.py`; zero `vidcraft.mcp` imports remain in `src/vidcraft/app/` (`domain -> render` remains for `P04`). | `Partially Resolved` (`P03`) | `P03` / `P04` | `app/review_evidence.py` decoupled via `app/execution.py` and verified by AST test (`test_p03_td01_app_layer_decoupled_from_mcp`); `domain/edit_plan.py` shared constants deferred to `P04` | Breaking legacy helper imports; mitigated via thin re-exports in `mcp/tools/preview.py` and `mcp/tools/render.py` |
| `TD-02` | Oversized modules | `codevideo_render.py` (`3,215`L), `ffmpeg_backend.py` (`3,130`L), `executor_v2_video.py` (`2,452`L), `browser_executor.py` (`2,038`L) | Slower code navigation, higher merge conflict surface, and mixed responsibilities inside render executors | `P2` | `P09` | Extract cohesive sub-helpers (e.g., filtergraph builders, isolation launchers) only when actively modifying those paths | Subtle FFmpeg graph or sandbox regressions if split blindly without parity coverage |
| `TD-03` | Duplicated doctor/diagnostics (Resolved in `P02`) | `cli.py:doctor_cmd` previously duplicated `ffmpeg -filters` probing already implemented in `config/diagnostics.py:ffmpeg_caps` | Resolved in `P02`: `cli.py:doctor_cmd`, `mcp/tools/settings_tools.py`, and `config/setup.py` now share unified read-only `diagnostics.inspect_environment` while keeping `diagnostics.collect()` shape compatible | `Resolved` (`P02`) | `P02` | Unified via `diagnostics.inspect_environment`; regression tests in `tests/test_p02_setup.py` and `tests/test_settings.py` | Preserve legacy `doctor` / `collect()` output tokens for existing consumers |
| `TD-04` | Untyped operation payloads | `PatchIn.ops: list[dict]` in `mcp/contracts.py:100` hides all `52` op schemas from `tools/list` | Agents cannot validate op arguments from MCP schema alone and spend extra calls on `op_catalog` + `op_inspect` | `P0` | `P03` | Keep `PatchIn.ops` backward compatible in Full Mode while introducing typed, task-focused high-level tools in Simple Mode | Schema bloat if `Op` union were inlined directly into Full Mode without Simple Mode |
| `TD-05` | Duplicate YAML presets | `presets/*.yaml` and `src/vidcraft/resources/*.yaml` hold identical copies (`effects.yaml`, `formats.yaml`) | Risk of editing only one file and causing editable-vs-wheel behavior drift | `P2` | `P00.1` / `P04` | Keep both for packaging/caller compatibility now, enforce byte+parsed equality via `test_p00_1_presets_and_packaged_resources_consistent`, and consolidate to single source in `P04` | Breaking external scripts reading `presets/` directly if deleted prematurely |

---

## 10. Benchmark Reproduction & Test Results

### Reproduction Commands

```bash
# 3-sample full Creator Baseline Benchmark (640x360 -> 1080p export)
uv run --no-sync python bench/bench_creator_baseline.py --samples 3 --out /tmp/creator_baseline_report_3x.json

# Quick CI-sized benchmark smoke
uv run --no-sync python bench/bench_creator_baseline.py --quick --out /tmp/creator_baseline_quick.json

# P00 fixtures, E2E success, failure workflows, and benchmark test
uv run --no-sync pytest tests/test_creator_p00_baseline.py -v
```

### P00 Verification Runs (`feat/creator-experience-p00`)

- `uv run --no-sync vidcraft-doctor`: `GREEN` (`ffmpeg 8.0.1` `libass=True`, `node v24.21.0`, `esbuild 0.21.0`, `tailwindcss 4.3.5`, `bwrap`, `prlimit`).
- `uv lock --check`: passed (`152` packages).
- `uv run --no-sync ruff check src tests bench/bench_creator_baseline.py`: passed (`All checks passed!`).
- `uv run --no-sync mypy src`: passed (`197` source files, `0` issues).
- `uv run --no-sync pytest tests/core -q`: `193 passed`.
- `uv run --no-sync pytest tests/test_wave13_mcp_clients.py tests/test_wave13_review_evidence.py tests/test_wave13_fast_preview.py tests/test_wave13_incremental_render.py -q`: `33 passed`.
- `uv run --no-sync pytest tests/test_creator_p00_baseline.py -v`: `4 passed` (with final import cleanup verified in Step 6).

---

## 11. Known Limitations & Recommended Implementation Order

- **Known limitations**: Executed only on Linux (`Ubuntu`, `x86_64`); Windows CI on Wave 13 commits and macOS remain `NOT_VERIFIED`; human natural Vietnamese speech MOS remains `NOT_VERIFIED`; `bench/bench_creator_baseline.py` uses synthetic FFmpeg `lavfi` clips rather than multi-hour camera footage.
- **Recommended implementation order**: `P00` (complete) -> `P01` (Product Presentation & First Impression) -> `P02` (Installation & Onboarding) -> `P03` (Simple MCP & Agent Orchestration) -> `P04` (Templates, Captions & Brand Kit) -> `P05` (Studio Web UI) -> `P06` -> `P07` -> `P08` -> `P09` -> `P10` -> `P11` (continuous milestone hardening + final release) -> `P12` (deferred).

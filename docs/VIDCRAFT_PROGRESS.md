# VIDCraft Creator Experience Progress

## Program Overview

- **Current development baseline**: `feat/wave13-production` (`164bba5`, fast-forward descendant of `master` `a4fd26c`, working branch `feat/creator-experience-p00`)
- **Git commit**: `164bba5` (plus uncommitted P00 working tree changes on `feat/creator-experience-p00`)
- **Active phase**: `P04` (next; `P03` Simple MCP complete)
- **Completed phases**: `P00`, `P00.1`, `P01`, `P02`, `P03`
- **Remaining phases**: `P04`, `P05`, `P06`, `P07`, `P08`, `P09`, `P10`, `P11`, `P12`
- **Current blockers**: None on Linux; native Windows Wave 13 CI, macOS, and natural human Vietnamese speech evaluation remain external environment dependencies for `P11`.

## Phase Status Summary

| Phase ID | Title | Status | Dependencies |
|---|---|---|---|
| `P00` | Baseline Audit and Benchmark Infrastructure | `DONE` | None |
| `P00.1` | Baseline Stabilization | `DONE` | `P00` |
| `P01` | Product Presentation and First Impression | `DONE` | `P00.1` |
| `P02` | Installation and Onboarding | `DONE` | `P00` |
| `P03` | Simple MCP and Agent Orchestration | `DONE` | `P00` |
| `P04` | Template Engine, Captions, and Brand Kit | `TODO` | `P03` |
| `P05` | VidCraft Studio Web UI | `TODO` | `P03` |
| `P06` | Text-Based Editing and Intelligent Cleanup | `TODO` | `P03`, `P04` |
| `P07` | Podcast to Shorts and Auto Reframe | `TODO` | `P05`, `P06` |
| `P08` | Creative Automation | `TODO` | `P04`, `P05` |
| `P09` | Creative QA and Render Performance | `TODO` | `P00`, `P05` |
| `P10` | Advanced Versioning and Project Handoff | `TODO` | `P05`, `P09` |
| `P11` | Cross-Platform Hardening and Release | `TODO` | Continuous after M1/M2/M3; final after `P10` |
| `P12` | Optional Ecosystem Expansion | `TODO` | `P11` + demand evidence |

---

## Phase P00: Baseline Audit and Benchmark Infrastructure

- **Phase ID**: `P00`
- **Name**: Baseline Audit and Benchmark Infrastructure
- **Status**: `DONE`
- **Dependencies**: None
- **Existing implementation**:
  - Wave 1-13 engine (`src/vidcraft/`), `bench/bench_1080p.py`, `bench/bench_wave13_*.py`, `bench/mcp_trace_proxy.py`, `docs/STATUS.md`, `docs/BENCHMARKS.md`, Wave 13 engineering reports (`164bba5`).
- **Missing requirements (resolved in P00)**:
  - Master roadmap (`docs/VIDCRAFT_PLAN.md`)
  - Progress ledger (`docs/VIDCRAFT_PROGRESS.md`)
  - Feature inventory across P01-P12 (`docs/engineering/CREATOR_FEATURE_INVENTORY.md`)
  - Consolidated Creator Baseline Audit (`docs/engineering/CREATOR_BASELINE_AUDIT.md`)
  - Reusable deterministic creator fixture factory (`tests/fixtures/creator_fixtures.py`)
  - Machine-readable MCP stdio creator benchmark (`bench/bench_creator_baseline.py`)
  - P00 baseline E2E success & failure workflow tests (`tests/test_creator_p00_baseline.py`)
- **P00 Acceptance Checklist**:
  - [x] `docs/VIDCRAFT_PLAN.md` created with P00-P12.
  - [x] `docs/VIDCRAFT_PROGRESS.md` created.
  - [x] Wave 13 reconciled with `master` baseline (`a4fd26c` -> `164bba5`).
  - [x] Feature inventory created (`docs/engineering/CREATOR_FEATURE_INVENTORY.md`).
  - [x] MCP tools audited and measured (`42` tools, `64,017` bytes JSON payload).
  - [x] Architecture audit completed with file/symbol/AST evidence.
  - [x] User journey audit completed across 12 workflows.
  - [x] Benchmark harness runnable (`bench/bench_creator_baseline.py`).
  - [x] Valid machine-readable benchmark JSON generated (`/tmp/creator_baseline_report_3x.json`).
  - [x] Reusable deterministic fixtures created (`tests/fixtures/creator_fixtures.py`).
  - [x] Baseline E2E success workflow verified (`test_p00_baseline_e2e_workflow_and_persistence`).
  - [x] Failure workflows verified (`test_p00_failure_workflows_preserve_integrity`: missing media, stale revision, invalid op, corrupt/missing ingest).
  - [x] Final post-edit P00 + core + lint + type checks verified.
  - [x] Audit report created (`docs/engineering/CREATOR_BASELINE_AUDIT.md`).
  - [x] Zero production behavior broken (production source files under `src/` untouched).
- **Files created / changed**:
  - `docs/VIDCRAFT_PLAN.md`
  - `docs/VIDCRAFT_PROGRESS.md`
  - `docs/engineering/CREATOR_FEATURE_INVENTORY.md`
  - `docs/engineering/CREATOR_BASELINE_AUDIT.md`
  - `tests/fixtures/creator_fixtures.py`
  - `bench/bench_creator_baseline.py`
  - `tests/test_creator_p00_baseline.py`
- **Tests added**:
  - `tests/test_creator_p00_baseline.py::test_p00_deterministic_fixtures`
  - `tests/test_creator_p00_baseline.py::test_p00_baseline_e2e_workflow_and_persistence`
  - `tests/test_creator_p00_baseline.py::test_p00_failure_workflows_preserve_integrity`
  - `tests/test_creator_p00_baseline.py::test_p00_creator_benchmark_harness_quick`
- **Test commands & results**:
  - `uv lock --check`: passed (`152` packages).
  - `uv run --no-sync ruff check src tests bench/bench_creator_baseline.py`: passed (`All checks passed!`).
  - `uv run --no-sync mypy src`: passed (`197` source files, `0` issues).
  - `uv run --no-sync pytest tests/core tests/test_creator_p00_baseline.py tests/test_golden_m1.py tests/test_expansion_skills.py -q`: `210 passed` (`0` failed, `0` skipped).
  - `uv run --no-sync pytest tests/test_wave13_mcp_clients.py tests/test_wave13_review_evidence.py tests/test_wave13_fast_preview.py tests/test_wave13_incremental_render.py -q`: `33 passed` (`0` failed, `0` skipped).
  - `git diff --check`: passed (`0` whitespace/conflict issues).
- **Benchmark references**:
  - `bench/bench_creator_baseline.py --samples 3 --out /tmp/creator_baseline_report_3x.json`:
    - `42` tools, `64,017` bytes payload, `19` MCP calls, `0.0` failure rate.
    - Medians: `server_startup_ms=1236.93`, `mcp_tool_discovery_ms=261.90`, `project_create_ms=52.66`, `asset_ingest_ms=490.77`, `timeline_dry_run_ms=20.56`, `timeline_commit_ms=6.92`, `frame_preview_cold_ms=476.20`, `frame_preview_warm_ms=12.63`, `render_preview_cold_ms=3617.79`, `render_preview_warm_ms=84.34`, `render_export_cold_ms=3661.52`, `render_export_warm_ms=85.22`, `caption_edit_to_preview_ms=717.89`.
    - Peak RSS: `101.67 MiB` client (`RUSAGE_SELF`), `1067.9 MiB` child tree (`RUSAGE_CHILDREN`).
- **Known limitations**:
  - Audited and benchmarked on Linux (`x86_64`) only; Windows CI on Wave 13 SHA and macOS remain `NOT_VERIFIED`.
  - Natural human Vietnamese speech evaluation remains `NOT_VERIFIED`.
- **Rollback procedure**:
  - All P00 changes live in `feat/creator-experience-p00` (`src/` untouched). Switching back to `feat/wave13-production` or `master` or removing the branch restores exact prior state.
- **Next recommended tasks**:
  - Continue with `P02` (Installation and Onboarding).

---

## Phase P00.1: Baseline Stabilization

- **Phase ID**: `P00.1`
- **Name**: Baseline Stabilization
- **Status**: `DONE`
- **Dependencies**: `P00`
- **Existing implementation**:
  - `src/vidcraft/app/assets.py`, `src/vidcraft/media/probe.py`, `src/vidcraft/mcp/server.py`, `src/vidcraft/render/qa.py`, `presets/*.yaml`, `src/vidcraft/resources/*.yaml`.
- **Missing requirements (resolved in P00.1)**:
  - Pre-copy media validation and explicit asset readiness states (`ready`, `registered`, `unverified`), zero junk copy on failure, `UNVERIFIED_ASSET` QA block.
  - Typed `MediaProbeError` (`FFPROBE_MISSING`, `PROBE_TIMEOUT`, `MEDIA_UNREADABLE`, `NO_MEDIA_STREAMS`, `UNSUPPORTED_CODEC`).
  - Complete MCP tool descriptions (`effect_inspect`, `asset_ingest`, `director`) matching live schemas (`42/42` non-empty).
  - Automated byte + parsed YAML parity test for `presets/*.yaml` vs `src/vidcraft/resources/*.yaml`.
  - Formal Technical Debt Register (`TD-01`..`TD-05`) in `docs/engineering/CREATOR_BASELINE_AUDIT.md`.
- **P00.1 Acceptance Checklist**:
  - [x] Invalid media behavior verified across 10+ cases (`test_p00_1_ingest_rejects_invalid_and_preserves_valid`).
  - [x] Zero junk copies in `source/` and zero invalid manifest entries on failed ingest.
  - [x] `42/42` MCP tools have non-empty, schema-consistent descriptions (`test_p00_1_mcp_tool_descriptions_non_empty_and_consistent`).
  - [x] `presets/*.yaml` and `src/vidcraft/resources/*.yaml` parity enforced by `test_p00_1_presets_and_packaged_resources_consistent`.
  - [x] Technical debt register documented in `docs/engineering/CREATOR_BASELINE_AUDIT.md`.
  - [x] Existing project and relink compatibility preserved (`tests/test_relink_hash.py` + `tests/test_wave1_security.py` pass).
- **Files created / changed**:
  - `src/vidcraft/media/probe.py`
  - `src/vidcraft/app/assets.py`
  - `src/vidcraft/mcp/tools/project.py`
  - `src/vidcraft/render/qa.py`
  - `src/vidcraft/mcp/server.py`
  - `docs/VIDCRAFT_PLAN.md`
  - `docs/engineering/CREATOR_BASELINE_AUDIT.md`
  - `tests/test_creator_p00_baseline.py`
  - `tests/test_p00_1_stabilization.py`

---

## Phase P01: Product Presentation and First Impression

- **Phase ID**: `P01`
- **Name**: Product Presentation and First Impression
- **Status**: `DONE`
- **Dependencies**: `P00.1`
- **Existing implementation**:
  - Technical `README.md`, 3-color `vidcraft demo`, `bench/demo_vertical_delivery.py`, `docs/MCP_WORKFLOW.md`, `docs/STATUS.md`.
- **Missing requirements (resolved in P01)**:
  - Product-first `README.md` with real hero contact sheet preview and zero unverified promises.
  - Offline 18s `1080x1920` flagship demo (`src/vidcraft/app/demo.py` + `cli.py`) with 5 scenes, motion, transitions, procedural stereo audio bed, multilingual UTF-8 captions, contact sheet, and `--smoke` legacy flag.
  - Shared 5-showcase runner (`src/vidcraft/app/showcase.py`) + `docs/SHOWCASE.md` + compact previews in `assets/showcase/` (`352K` total `assets/`).
  - `docs/CREATOR_GUIDE.md`, `docs/DEVELOPER_GUIDE.md`, `docs/PROMPTS.md` (20 bilingual prompts), `docs/TROUBLESHOOTING.md` (15 issues), `docs/CAPABILITIES.md`, updated `docs/README.md` & `docs/engineering/CREATOR_FEATURE_INVENTORY.md`.
- **P01 Acceptance Checklist**:
  - [x] Product-first `README.md` completed with real rendered hero preview (`assets/showcase/demo_contact_sheet.jpg`).
  - [x] Legacy smoke demo works (`vidcraft demo --smoke`).
  - [x] New default demo runs 100% offline (`vidcraft demo`, no API key, no AI weights, no Chromium).
  - [x] Demo creates an editable project (`vidcraft_demo_*`) verified via `open_project`, reopen, and title edit test.
  - [x] Demo includes clipping-free stereo audio, 5 scenes, motion, transitions, and readable UTF-8 captions (visually inspected via contact sheet).
  - [x] 5 reproducible showcases (`docs/SHOWCASE.md`) and 20 bilingual prompts (`docs/PROMPTS.md`) added.
  - [x] Creator Guide, Developer Guide, Troubleshooting, and Capabilities Matrix added.
  - [x] All internal documentation links and fragment anchors validated (`test_p01_documentation_internal_links_valid`, `test_local_document_links`).
  - [x] P00.1, P00, P01, core, and regression suites pass after final edits.
- **Files created / changed**:
  - `README.md`
  - `src/vidcraft/app/demo.py`
  - `src/vidcraft/app/showcase.py`
  - `src/vidcraft/cli.py`
  - `assets/showcase/*.jpg` (6 compact rendered preview images)
  - `docs/CREATOR_GUIDE.md`
  - `docs/DEVELOPER_GUIDE.md`
  - `docs/PROMPTS.md`
  - `docs/SHOWCASE.md`
  - `docs/TROUBLESHOOTING.md`
  - `docs/CAPABILITIES.md`
  - `docs/README.md`
  - `docs/engineering/CREATOR_FEATURE_INVENTORY.md`
  - `tests/test_p01_presentation_and_demo.py`
- **Benchmark references (P01 final vs P00 baseline)**:
  - `bench/bench_creator_baseline.py --samples 1 --out /tmp/creator_bench_p01_final.json`:
    - `42` tools, `63,910` bytes total payload (`-107` B vs P00 `64,017` B), `19` calls, `0.0` failure rate.
    - `server_startup_ms=1319.85`, `mcp_tool_discovery_ms=282.86`, `asset_ingest_ms=488.90`, `frame_preview_cold_ms=527.48`, `frame_preview_warm_ms=11.81`, `render_preview_cold_ms=3565.13`, `render_preview_warm_ms=83.76`, `render_export_cold_ms=3613.40`, `render_export_warm_ms=85.10`, `client_peak_rss_mb=100.78`, `child_peak_rss_mb=1067.42`.
  - Flagship offline demo (`vidcraft demo`, `18.0s`, `1080x1920` @ `30fps`): `render_time=30.95s`, `demo.mp4` `4.2 MB`, `demo_contact_sheet.jpg` `1.4 MB`.
- **Known limitations**:
  - Verified on Linux (`x86_64`) only; native Windows Wave 13+ CI and macOS remain `NOT_VERIFIED`.
  - Visual review performed via contact sheet & preview stills by agent; human creative review pending.
- **Next recommended tasks**:
  - Continue to `P02` -> now completed; proceed to `P03` (Simple MCP and Agent Orchestration).

---

## Phase P02: Installation and Onboarding

- **Phase ID**: `P02`
- **Name**: Installation, Onboarding and First-Run Experience
- **Status**: `DONE`
- **Dependencies**: `P00`
- **Existing implementation**:
  - `src/vidcraft/cli.py` (`doctor_cmd`), `src/vidcraft/config/diagnostics.py`, `src/vidcraft/config/manager.py`, `src/vidcraft/config/schema.py`, `src/vidcraft/settings.py`, `src/vidcraft/storage/atomic.py`.
- **Missing requirements (resolved in P02)**:
  - Unified read-only diagnostics inspection (`diagnostics.inspect_environment`, resolving `TD-03`) shared by `vidcraft doctor [--json]`, `vidcraft setup`, and MCP `settings_capabilities`.
  - Pure setup engine (`src/vidcraft/config/setup.py`): `inspect -> plan -> apply -> verify -> repair` with `Basic`, `Creator`, `Studio`, `Custom` profiles, hardware-backed model recommendations, workspace precedence/Unicode/space validation, and first-run P01 demo integration.
  - MCP client config adapter & atomic merger (`src/vidcraft/config/mcp_clients.py`): `generic`, `opencode` (`mcp.servers.vidcraft`, `type: local`, array `command`, `environment`), `codex` (TOML `[mcp_servers.vidcraft]`), `claude-code`, `cursor`, `vscode` (JSONC `"servers"`), `claude-desktop`, timestamped `.bak` backups, rollback on post-write verification failure, malformed file protection, secret scrubbing, and live MCP stdio handshake verification (`verify_mcp_stdio`).
  - Setup UX benchmark (`bench/bench_creator_setup.py`), `docs/INSTALLATION.md`, and Milestone 1 Acceptance Report (`docs/engineering/MILESTONE1_ACCEPTANCE_REPORT.md`).
- **P02 Acceptance Checklist**:
  - [x] `vidcraft setup` supports `Basic`, `Creator`, `Studio`, `Custom`, `--interactive`/`--non-interactive`, `--dry-run`, `--json`, `--workspace`, `--client`, `--apply-client`, `--verify`, `--demo`, `--repair`.
  - [x] Unified diagnostics (`TD-03` resolved) share read-only capability probes across `doctor`, `setup`, and `settings_capabilities`, with OS-aware remediation and backward-compatible `collect()`.
  - [x] Safe MCP config generation & atomic merge with `.bak` backup, malformed recovery, idempotency, secret redaction, and native CLI parity verified for `opencode` (`v2.4.6`) and `codex` (`0.177.3`).
  - [x] Real MCP stdio handshake verification (`--verify`) + setup-to-demo reopen/edit workflow pass (`tests/test_p02_setup.py`).
  - [x] Local wheel build tested from `/tmp` outside repository checkout (`uv build` + `vidcraft setup --dry-run --json`).
  - [x] Setup benchmark (`bench/bench_creator_setup.py`) and Milestone 1 Acceptance Report (`docs/engineering/MILESTONE1_ACCEPTANCE_REPORT.md`) completed.
- **Files created / changed**:
  - `src/vidcraft/config/diagnostics.py`
  - `src/vidcraft/config/mcp_clients.py`
  - `src/vidcraft/config/setup.py`
  - `src/vidcraft/mcp/tools/settings_tools.py`
  - `src/vidcraft/cli.py`
  - `bench/bench_creator_setup.py`
  - `tests/test_p02_setup.py`
  - `docs/INSTALLATION.md`
  - `docs/engineering/MILESTONE1_ACCEPTANCE_REPORT.md`
  - `README.md`, `docs/CREATOR_GUIDE.md`, `docs/TROUBLESHOOTING.md`, `docs/CAPABILITIES.md`, `docs/README.md`, `docs/VIDCRAFT_PLAN.md`, `docs/VIDCRAFT_PROGRESS.md`, `docs/engineering/CREATOR_FEATURE_INVENTORY.md`, `docs/engineering/CREATOR_BASELINE_AUDIT.md`
- **Known limitations**:
  - Verified natively on Linux (`x86_64`); native Windows Wave 13+ CI and macOS remain `UNVERIFIED` until `P11`.
  - External Electron desktop clients (`cursor`, `vscode`, `claude-desktop`) are format/merge-tested rather than GUI-driven.
- **Rollback procedure**:
  - Remove `setup_cmd` from `src/vidcraft/cli.py` and delete `src/vidcraft/config/setup.py` + `src/vidcraft/config/mcp_clients.py`; `config/manager.py`, `diagnostics.collect()`, and `doctor` remain intact.
- **Next recommended tasks**:
  - Proceed to Milestone 2 (`P03`: Simple MCP and Agent Orchestration).

---

## Phase P03: Simple MCP, Session Management and Agent Orchestration

- **Phase ID**: `P03`
- **Name**: Simple MCP, Session Management and Agent Orchestration
- **Status**: `DONE`
- **Dependencies**: `P00`
- **Existing implementation**:
  - `src/vidcraft/mcp/server.py` (`42` Full Mode tools), `src/vidcraft/mcp/tools/*`, `src/vidcraft/timeline/transaction.py`, `src/vidcraft/storage/jobs.py`, `src/vidcraft/config/mcp_clients.py`.
- **Requirements implemented in P03**:
  - Mode switch (`VIDCRAFT_MCP_MODE=full|simple`, `vidcraft mcp --mode`, `create_server(mode=...)`) preserving `42`-tool Full Mode default and rejecting invalid modes (`SCHEMA`, exit `2`) with zero silent fallback.
  - `10` curated creator-facing Simple Mode tools (`video_project`, `video_media`, `video_edit`, `video_analyze`, `video_caption`, `video_preview`, `video_export`, `video_history`, `video_status`, `video_cancel`) under `<= 20 KB` serialized `tools/list` (`17,631` B compact / `19,886` B bench vs `57,810` B / `63,910` B Full Mode).
  - Process-scoped session & proposal lifecycle (`src/vidcraft/mcp/session.py`): session isolation across projects and parallel sessions, TTL expiration, server-restart recovery via disk `project_id`, `propose`/`apply` proposal pinning + idempotent replay + `IDEMPOTENCY_CONFLICT`, and session-ownership undo protection.
  - Typed batch edit compiler (`src/vidcraft/mcp/simple_contracts.py`, `src/vidcraft/mcp/simple_tools.py`): 14 discriminated edit ops, exact `Fraction` rational conversion, unambiguous sec-vs-frames checks, `$prev`/`$N` batch linking.
  - `TD-01` resolution: shared `src/vidcraft/app/execution.py` decouples `src/vidcraft/app/review_evidence.py` from `vidcraft.mcp.*`.
  - P02 `setup --mcp-mode` + client mode detection/preservation + stdio Simple Mode verification + primary `skills/vidcraft/SKILL.md` + `bench/bench_creator_simple_mcp.py` + documentation (`docs/SIMPLE_MCP.md`, `docs/MCP_MODES.md`, `docs/AGENT_WORKFLOWS.md`, `docs/engineering/P03_SIMPLE_MCP_REPORT.md`).
- **P03 Acceptance Checklist**:
  - [x] Full Mode (`42` tools) and existing contracts 100% preserved.
  - [x] Simple Mode (`10` tools) verified over live MCP stdio (`17,631` B compact / `19,886` B bench `<= 20 KB`).
  - [x] Strict mode validation (`VIDCRAFT_MCP_MODE`, `vidcraft mcp --mode`, `vidcraft setup --mcp-mode`) with zero silent fallback.
  - [x] Session isolation, concurrent conflicts, TTL expiry, restart recovery, proposal lifecycle, idempotency, and cross-session undo guard verified.
  - [x] `TD-01` (`app/review_evidence.py -> vidcraft.mcp`) decoupled and verified by AST test.
  - [x] P02 setup integration (`simple|full`, preserve existing choice, all 7 client adapters, `verify_mcp_stdio`) passed.
  - [x] Primary `skills/vidcraft/SKILL.md` + updated `tests/test_expansion_skills.py` passed.
  - [x] 15 deterministic creator workflow evaluations + Full vs Simple 3-sample benchmark (`50.0%` call reduction `12 -> 6`, `69.5%` compact discovery reduction) passed.
- **Files created / changed**:
  - `src/vidcraft/app/execution.py`, `src/vidcraft/app/review_evidence.py`
  - `src/vidcraft/mcp/mode.py`, `src/vidcraft/mcp/session.py`, `src/vidcraft/mcp/simple_contracts.py`, `src/vidcraft/mcp/simple_tools.py`, `src/vidcraft/mcp/server.py`, `src/vidcraft/mcp/tools/common.py`, `src/vidcraft/mcp/tools/preview.py`, `src/vidcraft/mcp/tools/render.py`
  - `src/vidcraft/config/mcp_clients.py`, `src/vidcraft/config/setup.py`, `src/vidcraft/cli.py`
  - `skills/vidcraft/SKILL.md`, `skills/vidcraft/agents/openai.yaml`, `docs/SKILLS.md`
  - `bench/bench_creator_simple_mcp.py`, `tests/test_p03_simple_mcp.py`, `tests/test_expansion_skills.py`
  - `docs/SIMPLE_MCP.md`, `docs/MCP_MODES.md`, `docs/AGENT_WORKFLOWS.md`, `docs/engineering/P03_SIMPLE_MCP_REPORT.md`, `README.md`, `docs/CREATOR_GUIDE.md`, `docs/DEVELOPER_GUIDE.md`, `docs/MCP_WORKFLOW.md`, `docs/PROMPTS.md`, `docs/TROUBLESHOOTING.md`, `docs/CAPABILITIES.md`, `docs/README.md`, `docs/VIDCRAFT_PLAN.md`, `docs/VIDCRAFT_PROGRESS.md`, `docs/engineering/CREATOR_FEATURE_INVENTORY.md`, `docs/engineering/CREATOR_BASELINE_AUDIT.md`
- **Next recommended tasks**:
  - Proceed to `P04` (Template Engine, Captions, and Brand Kit).

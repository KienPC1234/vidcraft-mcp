# VIDCraft Creator Experience Progress

> **Nextgen reset (2026-12-27):** this ledger remains the historical record of
> P00–P12. The active architecture-reset branch is
> `refactor/nextgen-architecture-remotion`; current verified behavior is in
> [STATUS.md](STATUS.md), the optional Remotion adapter in
> [REMOTION_OPTIONAL.md](REMOTION_OPTIONAL.md), and revised priorities in
> [engineering/NEXT_ACTIONS.md](engineering/NEXT_ACTIONS.md).

## Program Overview

- **Current development baseline**: `master` after P04-P10 integration
- **Active phase**: `P11` remains `PARTIAL` pending external environment checks; `P10` is `DONE`; `P12` is `DEFERRED`
- **Completed phases**: `P00`, `P00.1`, `P01`, `P02`, `P03`, `P04`, `P05`, `P06`, `P07`, `P08`, `P09`, `P10`
- **Remaining phases**: `P11` external items (`NOT_VERIFIED`), `P12` deferred
- **Current blockers**: native Windows CI, macOS, human usability and consented natural Vietnamese speech evaluation remain `NOT_VERIFIED`

## Phase Status Summary

| Phase ID | Title | Status | Dependencies |
|---|---|---|---|
| `P00` | Baseline Audit and Benchmark Infrastructure | `DONE` | None |
| `P00.1` | Baseline Stabilization | `DONE` | `P00` |
| `P01` | Product Presentation and First Impression | `DONE` | `P00.1` |
| `P02` | Installation and Onboarding | `DONE` | `P00` |
| `P03` | Simple MCP and Agent Orchestration | `DONE` | `P00` |
| `P04` | Template Engine, Captions, and Brand Kit | `DONE` | `P03` |
| `P05` | VidCraft Studio Web UI | `DONE` | `P03` |
| `P06` | Text-Based Editing and Intelligent Cleanup | `DONE` | `P03`, `P04` |
| `P07` | Podcast to Shorts and Auto Reframe | `DONE` | `P05`, `P06` |
| `P08` | Creative Automation | `DONE` | `P04`, `P05` |
| `P09` | Creative QA and Render Performance | `DONE` | `P00`, `P05` |
| `P10` | Advanced Versioning and Project Handoff | `DONE` (Linux) | `P05`, `P09` |
| `P11` | Cross-Platform Hardening and Release | `PARTIAL` (Linux verified; Windows/macOS/Human `NOT_VERIFIED`) | Continuous after M1/M2/M3; final after `P10` |
| `P12` | Optional Ecosystem Expansion | `DEFERRED` (RFC gate + template only) | `P11` + demand evidence |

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


---

## Phase P04: Template Engine, Captions, and Brand Kit

- **Phase ID**: `P04`
- **Name**: Template Engine, Captions, and Brand Kit
- **Status**: `DONE`
- **Dependencies**: `P03`
- **Existing implementation**:
  - `src/vidcraft/render/design_tokens.py` (`BrandKit`, `TextStyle`, `Color`, `CanvasSpec`), `src/vidcraft/render/subtitle_ass.py`, `src/vidcraft/domain/models.py`, `src/vidcraft/domain/operations.py`, `src/vidcraft/timeline/handlers/*`, `src/vidcraft/resources/formats.yaml`.
- **Requirements implemented in P04**:
  - Versioned Pydantic `TemplateSpec` (`schema_version="1.0"`), registry, bounded `TemplateParam` validation, parameter overrides, aspect/capability compatibility checks with declarative fallback, and 10 built-in templates: Talking Head Pro, Viral Shorts, Podcast Clips, Vietnamese Karaoke, Clean Tutorial, Product Showcase, Cinematic Travel, Faceless Story, News Explainer, Corporate Minimal (`src/vidcraft/templates/`).
  - Declarative template compilation to standard tagged `timeline_patch` ops (`add_track`, `add_text`, `insert_clip`, `set_transform`, `motion_add`, `set_loudness`, `set_ducking`, `set_template_meta`) with `template_instance_id`/`template_role` on clips/tracks and deterministic clip ids; re-application/switch removes prior template-tagged layers so zero duplicate tracks/clips remain.
  - Additive `Project`/manifest template metadata (`template_id`, `template_version`, `template_instance_id`, `template_aspect`, `template_params`, nested `template`), legacy projects/manifests load untouched; `set_template_meta` op records provenance atomically.
  - Brand Kit persistence in manifest + timeline using `render.design_tokens.BrandKit` extended additively with `fonts`, `logo`, `watermark` overlay wiring (`BrandOverlay`); legacy string `brand_kit` entries still load. Logo/watermark assets compile to overlay tracks with placement/scale/opacity wiring.
  - Vietnamese font fallback chain validation (`validate_vietnamese_font_chain`: DejaVu Sans / Noto Sans / Be Vietnam Pro / Liberation Sans / Arial, no downloads) with honest ready/fallback/missing status warnings.
  - Safe-zone caption wrapping (`fit_caption_to_safe_zone`/`wrap_caption_text`) using `CanvasSpec` safe boxes, Pillow font metrics when resolvable, grapheme-cluster split fallback, no dropped diacritics, 8 ASS caption presets, and inline per-clip `text_style` palette/font rendering in `write_ass`.
  - Deterministic offline Pillow template preview renderer (`render_template_preview`) used by template preview APIs.
  - Canonical YAML loading through `resources.load_yaml_resource` (`src/vidcraft/resources/` source of truth); `presets/*.yaml` remains a byte-identical compatibility mirror for the existing parity test.
  - Additive wiring in Simple Mode (`video_project` actions `template_list`, `template_inspect`, `template_preview`, `apply_template`, `brand_kit_get`, `brand_kit_set`) and Full Mode `project_maintain` (`template_list`, `template_inspect`, `template_preview`, `template_apply`, `brand_kit_get`, `brand_kit_set`) preserving 42-tool Full / 10-tool Simple contracts and <=20 KB Simple schema.
- **P04 Acceptance Checklist**:
  - [x] Deduplicate YAML resource loading (`src/vidcraft/resources/` canonical).
  - [x] Implement versioned `TemplateSpec` schema, registry, compatibility check, and override validator.
  - [x] Implement Brand Kit persistence (colors, fonts, logo/watermark) and Vietnamese font fallback.
  - [x] Implement safe-zone caption wrapping and diacritic preservation checks.
  - [x] Implement all 10 templates with metadata, example inputs, preview output, and fallback behavior.
  - [x] Wire template application into Simple Mode and `timeline_patch` cleanly with idempotent re-application.
  - [x] Render checks pass for all 10 templates across 9:16, 16:9, 1:1 with Vietnamese captions and brand logo.
  - [x] E2E create -> apply -> override -> switch template -> PNG frame -> MP4 export verified offline.
- **Files created / changed**:
  - `src/vidcraft/templates/__init__.py`, `schema.py`, `registry.py`, `builtin.py`, `compiler.py`, `preview.py`, `service.py`
  - `src/vidcraft/app/brand_kit.py`, `src/vidcraft/app/projects.py`
  - `src/vidcraft/render/design_tokens.py`, `src/vidcraft/render/subtitle_ass.py`
  - `src/vidcraft/domain/models.py`, `src/vidcraft/domain/operations.py`
  - `src/vidcraft/timeline/handlers/clips.py`, `text.py`, `structure.py`, `coordinator.py`
  - `src/vidcraft/storage/store.py`, `src/vidcraft/resources/__init__.py`, `src/vidcraft/effects/registry.py`
  - `src/vidcraft/mcp/contracts.py`, `src/vidcraft/mcp/tools/project.py`, `src/vidcraft/mcp/simple_tools.py`, `src/vidcraft/mcp/server.py`
  - `tests/test_p04_templates.py`
- **Tests added**:
  - `tests/test_p04_templates.py` (11 tests: schema/registry metadata, override validation, aspect/capability fallback, legacy brand-kit/manifest compatibility, Vietnamese font chain, safe-zone diacritics across aspects, ASS presets/text style, idempotent re-apply/switch, all 10 templates x 3 aspects render with Vietnamese captions + brand logo, E2E export, canonical loader + Simple/Full wiring).
- **Test commands & results** (Linux, offline):
  - `PYTHONPATH=src uv run --no-sync ruff check src tests`: passed.
  - `PYTHONPATH=src uv run --no-sync mypy src`: passed (`218` source files, `0` issues).
  - Required verification pytest command (P04 + P05 + P00.1 + P03 + golden + ASS + audio captions): `40 passed`.
  - `PYTHONPATH=src uv run --no-sync pytest tests/test_expansion_skills.py tests/test_p01_presentation_and_demo.py::test_p01_documentation_internal_links_valid -q`: `14 passed`.
- **Known limitations**:
  - Template font chain reports missing/fallback honestly; actual glyph substitution is still performed by libass/fontconfig at render time.
  - Static brand-overlay opacity <1.0 is not supported by the overlay transform; compilation emits a warning instead of faking it.
  - `presets/*.yaml` compatibility mirrors remain on disk (byte-identical) because `test_p00_1_stabilization.py` locks their parity; production loading is canonical through `src/vidcraft/resources/`.
  - Verified on Linux x86_64; Windows/macOS remain P11 scope.
- **Rollback procedure**:
  - Remove `src/vidcraft/templates/` and the additive template/brand-kit branches; existing timelines/projects without `template_id`/`brand_kit` load untouched because all model/manifest fields are optional defaults.
- **Next recommended tasks**:
  - Proceed to `P06` (Text-Based Editing and Intelligent Cleanup).

---

## Phase P05: VidCraft Studio Web UI

- **Phase ID**: `P05`
- **Name**: VidCraft Studio Web UI
- **Status**: `DONE`
- **Dependencies**: `P03`
- **Existing implementation**:
  - `src/vidcraft/preview/transport.py`, `src/vidcraft/preview/service.py`, `src/vidcraft/storage/jobs.py`, `src/vidcraft/app/director_revision.py`, `src/vidcraft/cli.py`.
- **Requirements implemented in P05**:
  - Opt-in `src/vidcraft/studio/` package: loopback-only (`127.0.0.1`) `StudioServer` with per-start bearer token (constant-time compare; header `X-VidCraft-Token` / `Authorization: Bearer` / query token for browser media), strict query parsing, typed JSON error envelopes, rate-free bounded body/stream caps.
  - Routes: `/health`, static `/` + `/assets/*` allowlist, `/api/projects`, `/api/project`, `/api/timeline`, `/api/frame`, `/api/media/stream` (HTTP Range 206/416), `/api/waveform` (offline FFmpeg peak JSON), `/api/jobs` + `/api/jobs/{id}` + cancel, `/api/render/preview`, `/api/revisions`, `/api/revisions/diff`, `/api/comments`, `/api/approval`, `/api/export/profiles`, `/api/export`.
  - Strict path confinement to project workspace/static allowlist with traversal/symlink denial and security headers/CSP.
  - Self-contained dark-theme static HTML/CSS/JS UI (`index.html`, `styles.css`, `app.js`, no Node runtime): HTML5 player with play/pause/seek/frame step + PNG frame fallback, read-only multi-layer timeline with playhead/clip selection, waveform canvas, asset browser, live render jobs/progress/cancel, revision history/list + before/after comparison toggle/diff, frame-pinned comment form/list with jump-to-frame, approval + export profile picker/buttons, keyboard shortcuts, loading/empty/error states, responsive layout and accessible controls.
  - Frame comments persisted per revision through `app.director_revision` review storage (`meta/creative_reviews.json`) with additive optional `frame`, `timestamp_ms`, `comment_id` fields on `CreativeReviewIn`; readable by existing MCP `director` review tools and Simple Mode `video_status` (`creative_reviews` included).
  - Approval persisted per project/revision in `meta/studio_state.json`; export requires current-revision approval and reuses existing render jobs/profile delivery overrides.
  - CLI `vidcraft studio` entrypoint; zero import of `vidcraft.studio` from `vidcraft.mcp.*` and MCP/CLI import isolation verified by AST + fresh-subprocess checks.
- **P05 Acceptance Checklist**:
  - [x] Build loopback Studio API routes with strict `127.0.0.1` + token security.
  - [x] Build dark-theme minimalist Studio frontend with video player, frame stepping, timeline, keyboard shortcuts, responsive & accessible controls.
  - [x] Wire frame-pinned comments so MCP tools (`director` / `video_status`) read creator feedback directly.
  - [x] Implement before/after revision comparison view and export profile selector.
  - [x] Ensure `vidcraft.mcp.server` has zero dependency on Studio when Studio is off.
  - [x] Unit/integration tests: auth/token rejection, path traversal denial, stream range requests, job progress/cancel, comment round-trip to review storage, approval/export.
  - [x] Playwright Chromium browser test ran and passed offline on Linux (player controls/frame step, comment creation pinned to frame, comparison toggle, live render progress bar, approval -> export enabled).
- **Files created / changed**:
  - `src/vidcraft/studio/__init__.py`, `server.py`, `media.py`, `state.py`
  - `src/vidcraft/studio/static/index.html`, `styles.css`, `app.js`
  - `src/vidcraft/app/director_revision.py`, `src/vidcraft/storage/jobs.py`, `src/vidcraft/storage/store.py`, `src/vidcraft/cli.py`, `src/vidcraft/mcp/simple_tools.py`
  - `tests/test_p05_studio.py`, `docs/STUDIO.md`, `docs/README.md`, `skills/vidcraft/SKILL.md`
- **Tests added**:
  - `tests/test_p05_studio.py` (9 tests: loopback/auth/traversal, projects/timeline/frame/range/waveform, job progress/cancel, comments round-trip + MCP director + historical revision, revisions/history/diff + frontend contract, approval/export profiles/export/preview job, MCP zero-import isolation, CLI entrypoint, Playwright browser UI smoke).
- **Test commands & results** (Linux, offline):
  - `PYTHONPATH=src uv run --no-sync ruff check src tests`: passed.
  - `PYTHONPATH=src uv run --no-sync mypy src`: passed (`218` source files, `0` issues).
  - Required verification pytest command: `40 passed` (includes `9 passed` in `tests/test_p05_studio.py`, with Playwright test executed, not skipped).
- **Known limitations**:
  - Studio direct source streaming only serves assets inside the portable project folder (copy mode); link-mode sources outside the project are represented by rendered preview/export artifacts.
  - Studio is strictly review/comment/approve/export (no direct timeline mutation UI, by design).
  - Browser verification used the offline managed Chromium available in this Linux environment; Windows/macOS browser verification remains P11 scope.
- **Rollback procedure**:
  - Disable/remove the `studio` CLI command and `src/vidcraft/studio/` package; MCP server, timelines, and existing CLI editing are unchanged because Studio is opt-in and isolated.
- **Next recommended tasks**:
  - Proceed to `P06` (Text-Based Editing and Intelligent Cleanup); P07/P08 can now consume P04 templates and P05 Studio/comments.

---

## Phase P06: Text-Based Editing and Intelligent Cleanup

- **Phase ID**: `P06`
- **Name**: Text-Based Editing and Intelligent Cleanup
- **Status**: `DONE`
- **Dependencies**: `P03`, `P04` (implemented additively on the P03 baseline)
- **Implemented**:
  - `src/vidcraft/app/transcript_edit.py`: pure rational `TranscriptTimelineMapper` (exact `Fraction` source-ms to timeline-frame mapping across trimmed, split, and speed-adjusted clips; `src_rate_num/den` aware; speed-curve inverse support), deterministic Vietnamese + English filler and repeated-sentence detectors with confidence gating, `compile_delete_by_transcript` / `compile_trim_sentence` / `delete_by_transcript` / `trim_sentence`, synchronized video/audio/caption cuts, caption word retiming, enhanced silence cleanup (`build_enhanced_silence_ranges`, `detect_breath_windows`, `enhanced_silence_cleanup`), and subtitle translation (`compile_caption_translation`, `translate_captions`, `attach_translated_transcript`).
  - `src/vidcraft/app/transactions.py`: additive app-layer atomic transaction helper (`commit_ops`) preserving `dry_run`, `base_revision`, `request_id` idempotency, revision locks and source-rate stamping without importing the MCP layer.
  - `src/vidcraft/media/transcripts.py`: immutable raw transcript snapshot (`meta/transcripts/raw/<asset>.json`), editable transcript revision view/state (`meta/transcripts/editable/<asset>.json` + history), deletion-aware cue filtering, and translated transcript attachment preserving source timing.
  - `src/vidcraft/domain/operations.py` + `timeline/handlers/clips.py`: optional `SplitAt.right_clip_id` (backward-compatible) enabling compilers to emit exact `split_at` + `ripple_delete` op sequences.
  - MCP/simple wiring: `director(action="transcript_edit")` (delete/trim/detect/translate_captions/attach_translation/enhance_silence), Simple Mode `video_edit` `transcript` op, Simple Mode `video_caption(action="translate")`, and CLI `transcript-view`, `transcript-edit`, `transcript-translate`.
- **P06 Acceptance Checklist**:
  - [x] Immutable raw transcript preserved separately from editable transcript state.
  - [x] Rational source-to-timeline mapping supports trimmed, split, and speed-adjusted clips.
  - [x] Deterministic Vietnamese + English filler and repeated-sentence detection with confidence gates.
  - [x] Silence cleanup enhanced with configurable natural-pause padding and breath-energy protection over standard `remove_silence` semantics.
  - [x] Synchronized video/audio/caption ripple cuts and caption retiming via atomic standard ops.
  - [x] Subtitle translation attach/update preserving timing; raw transcript never overwritten.
  - [x] Full `42`-tool and Simple `10`-tool contracts preserved (`18,347` B simple schemas `<= 20 KB`).
- **Files created / changed**:
  - `src/vidcraft/app/transcript_edit.py`
  - `src/vidcraft/app/transactions.py`
  - `src/vidcraft/media/transcripts.py`
  - `src/vidcraft/domain/operations.py`
  - `src/vidcraft/timeline/handlers/context.py`, `src/vidcraft/timeline/handlers/clips.py`
  - `src/vidcraft/mcp/contracts.py`, `src/vidcraft/mcp/tools/director.py`, `src/vidcraft/mcp/simple_contracts.py`, `src/vidcraft/mcp/simple_tools.py`, `src/vidcraft/mcp/server.py`
  - `src/vidcraft/cli.py`
  - `tests/test_p06_transcript_editing.py`
  - `docs/TEXT_EDITING.md`, `docs/VIDCRAFT_PLAN.md`, `docs/VIDCRAFT_PROGRESS.md`, `docs/CAPABILITIES.md`, `docs/engineering/CREATOR_FEATURE_INVENTORY.md`
- **Verification evidence**:
  - `PYTHONPATH=src uv run --no-sync pytest tests/test_p06_transcript_editing.py -q`: `8 passed`.
  - Unit coverage: rational mapping on trimmed/split/speed clips, compiled `split_at`+`ripple_delete`+caption retiming, VI/EN filler + repeat confidence gating, low-confidence no-op preservation, immutable raw + dry-run/commit/idempotency/undo, translation timing preservation, enhanced silence padding/breath protection, Simple MCP wiring.
  - `PYTHONPATH=src uv run --no-sync ruff check src tests`: passed.
  - `PYTHONPATH=src uv run --no-sync mypy src`: passed (`209` source files).
  - Required regression command (`P06` + `P07` + `test_p03_simple_mcp` + `test_p00_1_stabilization` + `test_wave12_alignment` + `test_silence_grade`): `50 passed`.
- **Known limitations**:
  - Filler detection is lexical + timing/metadata driven (no acoustic model), so context-dependent discourse fillers intentionally remain below the auto-delete threshold for review.
  - Enhanced silence breath detection uses local PCM energy (soundfile/numpy/FFmpeg); missing optional decoders degrade to padding-only cleanup.
- **Rollback procedure**:
  - Remove additive modules (`app/transcript_edit.py`, `app/transactions.py`) and transcript-edit wiring; standard timeline revert remains the runtime rollback for committed edits.

---

## Phase P07: Podcast to Shorts and Auto Reframe

- **Phase ID**: `P07`
- **Name**: Podcast to Shorts and Auto Reframe
- **Status**: `DONE`
- **Dependencies**: `P05`, `P06` (implemented additively on the P03/P06 baseline)
- **Implemented**:
  - `src/vidcraft/app/podcast_shorts.py`: sentence segmentation + boundary snapping, deterministic topic segmentation, transparent structural/hook candidate scoring with human-readable `reason` and hook metadata (explicitly `viral_guarantee: false`), overlap/duplicate suppression, smooth auto-reframe keyframe generator (`motion_add` x/y with smooth interpolation), active-speaker selection, lost-subject hold/decay, scene-change reset, split-screen fallback metadata, classical camera fallback and center-weighted fallback, manual framing override, non-destructive child variant projects (link-ingested source, original never mutated), automatic VI/EN captions via standard text ops, and resumable batch preview/export via `storage/jobs.py` with atomic temp-to-final artifact publication and no partial `done`.
  - `src/vidcraft/media/detect.py`: hardened `reframe_windows` (sanitizes malformed/out-of-range boxes, optional `smooth=True` temporal smoothing, existing default behavior preserved).
  - MCP/CLI wiring: `director(action="podcast_shorts")` (plan/create/create_and_preview/create_and_export/batch_preview/batch_export/resume_batch/status/reframe via `brief`), Simple Mode `video_analyze(action="shorts")`, CLI `shorts`.
- **P07 Acceptance Checklist**:
  - [x] Sentence-boundary snapping prevents mid-sentence cuts; topic segmentation deterministic.
  - [x] Candidate scoring exposes structural/hook signals + reason + hook metadata; overlap/duplicate suppression; no guaranteed-viral claims.
  - [x] Smooth auto-reframe supports active speaker, classical/center fallback, lost-subject smoothing, scene-change handling, split-screen fallback, manual override.
  - [x] Non-destructive child variant projects with automatic VI/EN captions; original project timeline/assets unchanged.
  - [x] Resumable batch preview and batch export verified with failure/resume and ffprobe validation.
- **Files created / changed**:
  - `src/vidcraft/app/podcast_shorts.py`
  - `src/vidcraft/media/detect.py`
  - `src/vidcraft/mcp/contracts.py`, `src/vidcraft/mcp/tools/director.py`, `src/vidcraft/mcp/simple_tools.py`, `src/vidcraft/mcp/server.py`
  - `src/vidcraft/cli.py`
  - `tests/test_p07_podcast_shorts.py`
  - `docs/PODCAST_SHORTS.md`, `docs/VIDCRAFT_PLAN.md`, `docs/VIDCRAFT_PROGRESS.md`, `docs/CAPABILITIES.md`, `docs/engineering/CREATOR_FEATURE_INVENTORY.md`
- **Verification evidence**:
  - `PYTHONPATH=src uv run --no-sync pytest tests/test_p07_podcast_shorts.py -q`: `7 passed`.
  - Unit coverage: sentence boundary clamping, duplicate/overlap suppression + rationale/no viral claims, smoothing bounds/editability, active speaker, lost subject, scene change, split-screen, manual override, classical/center fallbacks, `detect.reframe_windows` hardening, resumable job failure/resume without partial done, synthetic multi-scene/multi-subject integration creating `>= 2` vertical variants with valid crop keyframes + VI/EN captions while original stays untouched, and batch export verified by ffprobe (1080x1920 video+audio).
  - `PYTHONPATH=src uv run --no-sync ruff check src tests`: passed.
  - `PYTHONPATH=src uv run --no-sync mypy src`: passed (`209` source files).
  - Required regression command: `50 passed`.
- **Known limitations**:
  - YOLO detection remains optional and local-only; when weights/ultralytics are absent the pipeline uses provided tracks, classical camera tracking if requested, or center-weighted fallback (never downloads weights).
  - Split-screen fallback emits transparent metadata/regions and keeps editable single-clip motion keyframes; full two-region compositor layouts remain manual/agent-applied.
- **Rollback procedure**:
  - Remove additive `app/podcast_shorts.py` and director/CLI/simple wiring; child projects are independent and can be deleted without touching the source project.
---

## Phase P08: Creative Automation

- **Phase ID**: `P08`
- **Name**: Creative Automation
- **Status**: `DONE`
- **Branch**: `feat/creator-p08-p09` (additive implementation; `P04`/`P05` dependencies remain separate on this branch)
- **Dependencies**: `P04`, `P05` per roadmap (core primitives already present)
- **Requirements implemented in P08**:
  - `src/vidcraft/app/creative_auto.py`: offline-first B-roll matching from manifest/local metadata and Production Library metadata (lexical/tag scoring, local boost; external suggestions always `requires_approval=True` / `eligible_for_timeline=False` until explicitly approved).
  - Strict external asset gate `acquire_external_asset`: `POLICY` before any resolve/fetch when unapproved, not acquisition-eligible, or license policy refuses (`DENIED`/`UNKNOWN`/`REVIEW_REQUIRED` without explicit opt-in); accepted candidates delegate to existing `providers.service.acquire`.
  - Beat alignment: exact rational seconds→integer frames from `media_scan` beats / supplied beat grids; `nearest|before|after` snapping with max shift, monotonic `min_gap_frames` cut alignment, beat-aligned shot planner.
  - Speech-aware ducking: emits existing `set_ducking` op (`compile_ducking_plan`) plus deterministic attack/release gain envelope; speech ranges from transcript cues or inverted classical silence detection.
  - SFX suggestion/placement: local-first + Production Library SFX suggestions; explicit `add_track` + `insert_clip(at_frame=...)` placement with optional beat snap; unapproved external overrides raise `POLICY`.
  - Editable motion-graphics presets: `animated_title`, `lower_third`, `callout`, `progress_bar`, `kinetic_typography`, `logo_animation`, `animated_chart`, `intro_outro`; compile into standard `timeline_patch` ops (`add_track`/`add_text`/`insert_clip`/`set_transform`/`motion_add`/`caption_words`) with explicit frame anchors (no append/ripple shift).
  - Offline deterministic Pillow frame renderer + Pillow frames → pinned FFmpeg MP4 (`render_preset_frame` / `render_preset_offline`), temporary frames always cleaned and output published atomically; Chromium not required. Optional VCM metadata only.
  - Additive MCP exposure via existing `director(action="creative_auto")`; Full 42-tool and Simple 10-tool surfaces preserved.
  - Documentation: `docs/CREATIVE_AUTOMATION.md`.
- **P08 Acceptance Checklist**:
  - [x] Offline-first B-roll matching and beat-synchronized cut alignment implemented and tested.
  - [x] Automatic speech-aware ducking (`set_ducking` + envelope) and SFX placement implemented and tested.
  - [x] All eight editable presets compile to standard ops and render via offline Pillow/FFmpeg fallback without Chromium.
  - [x] Rights-policy/approval gates block unapproved/denied/unknown external assets before download; tested with mocked fetch guard.
  - [x] Timing preservation verified: applying preset/SFX/ducking ops leaves unrelated V1 clip start/duration unchanged.
  - [x] Flagship Workflow B (fixtures → B-roll/beats/ducking/SFX/preset → export → ffprobe) and Workflow C (prompt → preset → editable edit → offline render/export → ffprobe) pass offline.
- **Files created / changed**:
  - `src/vidcraft/app/creative_auto.py`
  - `src/vidcraft/mcp/contracts.py`, `src/vidcraft/mcp/tools/director.py`
  - `src/vidcraft/domain/models.py` (additive `brand_kit`/`template_id` identity fields used by P09 signatures)
  - `tests/test_p08_creative_automation.py`
  - `docs/CREATIVE_AUTOMATION.md`, `docs/VIDCRAFT_PLAN.md`, `docs/VIDCRAFT_PROGRESS.md`
- **Tests added**:
  - `tests/test_p08_creative_automation.py` (6 tests: beat snapping, ducking/speech ranges, presets offline/timing, approval gate, Workflow B E2E, Workflow C E2E).
- **Rollback procedure**:
  - Remove `app/creative_auto.py`, the `creative_auto` action in `mcp/contracts.py`/`mcp/tools/director.py`, additive `Project.brand_kit/template_id` fields (or leave defaults), and `tests/test_p08_creative_automation.py`; core timeline/VCM/qa behavior is untouched.
- **Known limitations**:
  - B-roll matching is metadata/lexical (optional CLIP search remains opt-in separate); VCM Chromium preset enhancement is optional metadata only, not wired as a second renderer; verified on Linux.

---

## Phase P09: Creative QA and Render Performance

- **Phase ID**: `P09`
- **Name**: Creative QA and Render Performance
- **Status**: `DONE`
- **Branch**: `feat/creator-p08-p09`
- **Dependencies**: `P00`, `P05` per roadmap
- **Requirements implemented in P09**:
  - `src/vidcraft/render/creative_qa.py`: deterministic advisory detectors for caption overflow, caption readability contrast (WCAG ratio from supplied background samples), safe-zone violations, face obstruction (supplied boxes), shot pacing, transition density, audio clipping and audio balance (supplied metrics or explicit clip-gain fallback). Every finding has `frame`, `timestamp_sec`, `evidence`, `measurements`, `severity` in `advisory|warn`, `advisory_only=True`; no block/fail/delete/taste verdict.
  - Unified reporting: `CreativeQAReport` + `findings_as_evidence` maps into existing `inspect_evidence` `EvidenceFinding` schema (`category="creative"`, creative `warn`→`warn`, `advisory`→`info`); `app.review_evidence.run_project_creative_qa` and additive `director(action="creative_qa")`.
  - Additive cache invalidation helpers in `render/cache_keys.py` (`font_attachment_key`, `matte_key`, `nested_sequence_key`, `brand_kit_key`, `template_key`, `creative_preset_key`) + preview signatures include font/matte/nested/brand-kit/template identity; `FRAME_SIGNATURE_VERSION` bumped to `preview-frame/5`.
  - Renderer/fallback telemetry: `ProjectFrameResult.telemetry` + MCP `renderer_telemetry` (renderer, v2/v1 path, cache hit, fallback reason, v2 refusal code); `render_compile` exposes plan/export/preview policy telemetry; preview/export job artifacts carry `renderer_telemetry` and incremental render record.
  - Performance/parity evidence: `bench/bench_creator_baseline.py::compare_reports` helper; golden-fixture v2 preview vs v1 FFmpeg export pixel parity; clean vs incremental audio-bed parity; stale-cache-never-served E2E after caption + brand-kit edits; cancellation cleanup (killed/reaped child, no partial/temp, `on_abort` cleanup).
  - Documentation: `docs/CREATIVE_QA.md`.
- **P09 Acceptance Checklist**:
  - [x] Deterministic Creative QA detectors implemented, separate from `render/qa.py`, with advisory/warn severity only and frame/timestamp/measurement evidence.
  - [x] Unified reporting helper compatible with existing `inspect_evidence` schema and additive director action.
  - [x] Cache invalidation matrix tested for timeline edits, font attachments, mattes, nested sequences, brand-kit/template mutations, incremental chunk fonts/captions/mattes and audio bed duck/loudness.
  - [x] Stale cache never served E2E (preview cache miss + changed output after edits); technical + creative QA run on edited revision.
  - [x] Telemetry recorded for v2 preview, v1 fallback reason, compile/export plan outputs and render artifacts.
  - [x] V1/V2 parity: small golden fixture v2 preview vs v1 export frame MAE measured `1.374` (bound `< 12.0`); clean vs incremental audio parity asserted `< 0.02` MAE; existing Wave 13 cancellation soak test passes; existing memory/FD soak tests remain the load checks.
  - [x] Benchmark comparison helper against P00 baseline added and tested; real run recorded below without invented claims.
- **Files created / changed**:
  - `src/vidcraft/render/creative_qa.py`
  - `src/vidcraft/render/cache_keys.py`, `src/vidcraft/preview/signature.py`, `src/vidcraft/preview/contracts.py`, `src/vidcraft/preview/evaluator.py`
  - `src/vidcraft/domain/models.py`, `src/vidcraft/app/projects.py`
  - `src/vidcraft/app/execution.py`, `src/vidcraft/app/review_evidence.py`
  - `src/vidcraft/mcp/contracts.py`, `src/vidcraft/mcp/tools/director.py`, `src/vidcraft/mcp/tools/render.py`, `src/vidcraft/mcp/tools/common.py`, `src/vidcraft/mcp/simple_tools.py`
  - `bench/bench_creator_baseline.py` (additive `compare_reports` helper)
  - `tests/test_p09_qa_and_perf.py`
  - `docs/CREATIVE_QA.md`, `docs/VIDCRAFT_PLAN.md`, `docs/VIDCRAFT_PROGRESS.md`
- **Verification commands & results**:
  - `PYTHONPATH=src uv run --no-sync ruff check src tests`: `All checks passed!` (also checked `bench/bench_creator_baseline.py`).
  - `PYTHONPATH=src uv run --no-sync mypy src`: `Success: no issues found in 208 source files`.
  - `PYTHONPATH=src uv run --no-sync pytest tests/test_p08_creative_automation.py tests/test_p09_qa_and_perf.py tests/test_p03_simple_mcp.py tests/test_wave13_incremental_render.py tests/test_golden_m1.py -q`: `30 passed` (P08 6 + P09 8 + existing 16).
  - `PYTHONPATH=src uv run --no-sync pytest tests/core/test_cache_keys.py tests/test_cache_invalidation.py tests/test_creator_p00_baseline.py -q`: `49 passed`.
  - `PYTHONPATH=src uv run --no-sync pytest tests/test_wave13_soak.py::test_soak_mid_encode_and_mid_mux_cancel_no_partial_or_orphans -q`: `1 passed`.
- **Benchmark reference (honest, single run on this Linux host)**:
  - `PYTHONPATH=src uv run --no-sync python bench/bench_creator_baseline.py --samples 1 --out /tmp/opencode/p09_creator_bench.json` (640x360, 2s clips, cold then warm): `42` tools, `63,942` B payload (`-75` B vs documented P00 `64,017` B), `19` calls, `0.0` failure rate; `server_startup_ms=1354.99`, `mcp_tool_discovery_ms=295.64`, `project_create_ms=175.37`, `asset_ingest_ms=500.77`, `timeline_dry_run_ms=18.42`, `timeline_commit_ms=7.02`, `frame_preview_cold_ms=529.93`, `frame_preview_warm_ms=17.77`, `render_preview_cold_ms=3492.23`, `render_preview_warm_ms=84.99`, `render_export_cold_ms=3422.06`, `render_export_warm_ms=84.63`, `caption_edit_to_preview_ms=697.06`; client peak RSS `100.61 MiB`, child `1067.27 MiB`.
  - Compared via `compare_reports` against documented P00 3-sample medians: preview/export cold improved (`-3.47%` / `-6.54%`) and warm export `-0.69%`; startup/ingest/frame-preview cold and project create were slower in this single sample (`+9.54%`, `+2.04%`, `+11.28%`, `+233.02%`). This is a single sample vs P00 3-sample median, not an apples-to-apples speed claim; no regression was hidden.
- **Rollback procedure**:
  - Remove `render/creative_qa.py`, `run_project_creative_qa`/`creative_qa` action, additive cache key helpers/signature fields/telemetry fields, `compare_reports`, and P09 docs/tests; technical `qa.py` and the v1 reference renderer remain default.
- **Known limitations**:
  - Creative QA contrast/face/audio detectors require supplied measurements/boxes when not present on the timeline (no invented values); V2 preview still falls back to v1 reference for complex stacks (telemetry reports the reason); verified on Linux only.
---

## Phase P10: Advanced Versioning and Project Handoff

- **Phase ID**: `P10`
- **Name**: Advanced Versioning and Project Handoff
- **Status**: `DONE` (Linux `x86_64`, 2026-12-27)
- **Dependencies**: `P05`, `P09` (implementation is additive and independent of their UI/QA surfaces in this worktree)
- **Implemented**:
  - `src/vidcraft/app/variants.py`: independent non-destructive variants (`create_variant`, `variant_patch`, `list_variants`, `get_variant`, `revert_variant`), immutable named snapshots (`create_snapshot`, `list_snapshots`, `restore_snapshot`), deterministic structured `timeline_diff`/`diff_variants`, visual A/B `visual_frame_diff`/`frame_diff`, and selective cross-variant sync (`selective_sync`/`apply_selective_sync`, default `scope="captions"`). Divergent target edits raise `CONFLICT`; `merge_variants` refuses auto-merge on conflicts.
  - Selective caption sync replaces only text tracks and verifies target audio tracks are unchanged; variant `base_project` is stored for three-way conflict detection.
  - `src/vidcraft/storage/store.py`: strictly additive optional `variants` / `snapshots` metadata in `.vidcraft/project.json`, preserving legacy keys and loading Wave 1-13 manifests and v1 root `timeline.json` unchanged.
  - `src/vidcraft/resources/formats.yaml` + `presets/formats.yaml`: additive `tiktok_vertical`, `youtube_shorts`, `instagram_reels` delivery/safe-zone profiles with platform and delivery metadata (preset parity preserved).
  - `src/vidcraft/app/maintain.py`: structured `missing_media_report`, additive `relink_project` report fields (`relinked_details`, `summary`, `hash_mismatch_details`, `missing_media`), `delivery_report`, `validate_project_portable`, `validate_package`, `import_package`; `project_health` now includes `missing_media`, `delivery`, `portable_validation`; `package_project` includes `portable_validation` and `package_validation`.
  - Additive app service exports and CLI commands: `vidcraft delivery`, `vidcraft missing-media`, `vidcraft validate-package`, `vidcraft import-package`, `vidcraft variants list|create|patch|snapshot|restore|diff|sync|revert`. MCP Full Mode stayed at `42` tools and Simple Mode at `10` tools/size gate.
- **Tests added**: `tests/test_p10_versioning_handoff.py` (`7` tests) covering deterministic timeline diff, independent variants, captions-only sync preserving audio, conflict refusal on selective sync and merge, snapshots/revert/restore preserving assets, visual frame diff, delivery profiles/reports, legacy schema loading, and package -> fresh-workspace import -> validate -> relink moved external footage -> FFmpeg export (`1080x1920` verified with `ffprobe`).
- **Verification commands & results**:
  - `PYTHONPATH=src uv run --no-sync ruff check src tests`: `All checks passed!`
  - `PYTHONPATH=src uv run --no-sync mypy src`: `Success: no issues found in 207 source files`
  - Required suite (`tests/test_p10_versioning_handoff.py`, `tests/test_p11_hardening.py`, `tests/test_relink_hash.py`, `tests/test_p00_1_stabilization.py`, `tests/test_p03_simple_mcp.py`, `tests/test_p02_setup.py`): `38 passed`
  - Regression check (`tests/test_p01_presentation_and_demo.py`, `tests/test_expansion_skills.py`, `tests/test_history.py`, `tests/test_wave1_packaging.py`, `tests/test_jobs.py`): `34 passed`
- **Files created / changed**:
  - `src/vidcraft/app/variants.py` (new)
  - `src/vidcraft/storage/store.py`, `src/vidcraft/app/maintain.py`, `src/vidcraft/app/service.py`, `src/vidcraft/cli.py`
  - `src/vidcraft/resources/formats.yaml`, `presets/formats.yaml`
  - `tests/test_p10_versioning_handoff.py`
- **Known limitations**:
  - Platform safe-zone insets are approximate UI reservations and require previewing against live platform chrome.
  - Variant conflicts are refused, never auto-merged; captions-only sync intentionally does not copy video/audio/policy changes.
  - Verified on Linux only; Windows/macOS runtime remains `NOT_VERIFIED` under P11.
- **Next recommended tasks**:
  - Continue external P11 platform/human checks; use `delivery_report` safe zones when P04 caption wrapping lands.

---

## Phase P11: Cross-Platform Hardening and Release

- **Phase ID**: `P11`
- **Name**: Cross-Platform Hardening and Release
- **Status**: `PARTIAL` (Linux hardening verified; environment blockers remain open/`NOT_VERIFIED`)
- **Dependencies**: Continuous; final release acceptance after `P10`
- **Implemented / verified on Linux (2026-12-27)**:
  - `tests/test_p11_hardening.py` (`8` tests, `0` skipped in this environment): Unicode/space workspace roundtrip; legacy manifest/timeline migration preserving unknown keys; missing-media failure injection + structured reports/relink; missing `ffmpeg`/`ffprobe` diagnostics and strict ingest rejection; background job cancellation/abort cleanup and persisted running/queued recovery to `interrupted` + retry; CLI `setup`/`doctor`/`demo --smoke`; offline fresh-wheel build (`uv build --wheel --offline`) + isolated venv install + installed `vidcraft setup --dry-run --json` + uninstall smoke; doc-link/anchor audit.
  - `docs/RELEASE_NOTES.md`, `docs/MIGRATION_GUIDE.md`, `docs/ROLLBACK_GUIDE.md`, updated `docs/STATUS.md` and `README.md` with truthful Linux-only evidence and `NOT_VERIFIED` labels.
  - `.github/workflows/ci.yml` left unchanged: existing shard discovery automatically includes new `tests/test_*.py`, and the existing Linux wheel smoke remains valid; no CI run result is claimed from this local environment.
- **Open / `NOT_VERIFIED` (not claimed)**:
  - Native Windows CI on this branch/commit and macOS runtime/packaging checks.
  - Human usability evaluation and consented natural Vietnamese speech listening evaluation.
  - True cross-version upgrade and low-resource limit checks (same-version reinstall/fresh install/uninstall smoke only).
  - Full Flagship Workflows A/B/C E2E (P06/P08 dependencies not present in this worktree).
- **Files created / changed**: `tests/test_p11_hardening.py`, `docs/RELEASE_NOTES.md`, `docs/MIGRATION_GUIDE.md`, `docs/ROLLBACK_GUIDE.md`, `docs/STATUS.md`, `README.md`, `docs/README.md`, `docs/rfcs/*`.
- **Next recommended tasks**:
  - Run native Windows/macOS CI and human/natural-speech evaluation in the release environment; update `docs/STATUS.md` and these checkboxes only with recorded evidence.

---

## Phase P12: Optional Ecosystem Expansion

- **Phase ID**: `P12`
- **Name**: Optional Ecosystem Expansion
- **Status**: `DEFERRED`
- **Dependencies**: `P11` `DONE` + documented demand evidence
- **Implemented (gating framework only)**:
  - `docs/rfcs/README.md`: P11-first gate, evidence-before-design rule, required RFC sections, status vocabulary (`DRAFT`/`PROPOSED`/`APPROVED`/`IMPLEMENTED`/`REJECTED`/`DEFERRED`), and candidate list (all deferred).
  - `docs/rfcs/RFC-0000-template.md`: `DEFERRED` template covering user need, evidence/demand, design, maintenance cost/ownership, performance budget, acceptance criteria/test plan, rollback plan, and decision log.
  - `tests/test_p11_hardening.py::test_p12_rfc_gate_docs_exist_and_stay_deferred` verifies docs exist and no marketplace/plugin SDK implementation was added.
- **Not built (intentionally deferred)**: Template SDK, community gallery/marketplace, plugin SDK, new providers, background removal, AI dubbing, advanced multicam/3D, additional render backends.
- **Known limitations**: P11 is still `PARTIAL`; no P12 proposal has demand evidence or an approved RFC.
- **Next recommended tasks**:
  - Revisit only after P11 `DONE` and documented user demand; copy `RFC-0000-template.md` per proposal and keep status `DEFERRED` until approved.

---

## P10-P12 Verification Evidence (2026-12-27, Linux `x86_64`)

| Command | Result |
|---|---|
| `PYTHONPATH=src uv run --no-sync ruff check src tests` | `All checks passed!` |
| `PYTHONPATH=src uv run --no-sync mypy src` | `Success: no issues found in 207 source files` |
| `PYTHONPATH=src uv run --no-sync pytest tests/test_p10_versioning_handoff.py tests/test_p11_hardening.py tests/test_relink_hash.py tests/test_p00_1_stabilization.py tests/test_p03_simple_mcp.py tests/test_p02_setup.py -q` | `38 passed` |
| `PYTHONPATH=src uv run --no-sync pytest tests/test_p01_presentation_and_demo.py tests/test_expansion_skills.py tests/test_history.py tests/test_wave1_packaging.py tests/test_jobs.py -q` | `34 passed` |
| `tests/test_p11_hardening.py` fresh wheel test | Built wheel offline, installed into isolated venv with cached deps, ran installed `vidcraft setup --dry-run --json`, uninstalled and verified import fails (`0` skipped in this environment) |

No Windows CI, macOS, human usability, or natural Vietnamese speech evaluation result is claimed or invented here.

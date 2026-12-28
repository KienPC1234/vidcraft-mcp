# VIDCraft Creator Experience Master Plan

> **Nextgen reset note (2026-12-27):** sequential execution of P04–P12 is
> paused as the primary queue. The plans below are preserved as historical
> inputs. Active priorities, the capability-based architecture decision
> (FFmpeg delivery + VCM + optional experimental Remotion), and stop/defer
> decisions live in [Engineering priorities](engineering/NEXT_ACTIONS.md) and
> the [Remotion evaluation](engineering/REMOTION_EVALUATION.md).

## Program Overview

**VIDCRAFT CREATOR EXPERIENCE** is a 13-phase engineering and product program (`P00` to `P12`) designed to evolve VidCraft-MCP from a capable local editing engine into an approachable, fast, local-first AI video editing product.

### Target User Experience

```
Install -> Import media -> Describe desired video -> AI creates an editable draft -> Preview -> Request changes -> Approve -> Export
```

### Priority Audiences

1. Developers building with AI Agents and MCP clients.
2. Content creators.
3. TikTok, Instagram Reels, and YouTube Shorts creators.
4. Podcasters.
5. YouTubers.
6. Content production automation operators.

### Three Flagship Workflows

| ID | Workflow | Core Outcome |
|---|---|---|
| A | Podcast to Shorts | One long-form recording produces multiple editable, reframed vertical clips with captions |
| B | Raw Footage to Finished Video | Unedited footage becomes a paced, color/audio-balanced, captioned edit |
| C | Prompt to Motion Graphics | Natural-language brief generates editable animated titles, lower thirds, callouts, or charts |

### Product Principles

Local-first, editable, reversible, agent-friendly, progressive disclosure, sensible defaults, minimal configuration, human reviewable, offline capable for core features, no mandatory cloud dependency, and strict backward compatibility across existing MCP tools, schemas, saved projects, CLI, skills, and asset manifests.

### Architecture Mapping (4-Layer Model)

| Proposed Layer | Responsibility | Existing Repository Mapping |
|---|---|---|
| Layer 1: Creator-facing workflows | High-level creator entrypoints, Simple MCP mode, Studio UI, CLI setup | `src/vidcraft/mcp/server.py`, `src/vidcraft/cli.py`, future Studio UI & Simple Mode facade |
| Layer 2: High-level orchestration | Brief compilation, narration planning, director QA/evidence, template application | `src/vidcraft/app/` (`director_revision.py`, `narration.py`, `review_evidence.py`, `projects.py`, `assets.py`, `maintain.py`, `codevideo.py`), `src/vidcraft/domain/edit_plan.py` |
| Layer 3: Existing editing and AI services | Typed ops, effect catalog, STT/alignment, TTS, semantic/CLIP/YOLO, providers | `src/vidcraft/domain/operations.py`, `src/vidcraft/effects/registry.py`, `src/vidcraft/media/`, `src/vidcraft/ai/`, `src/vidcraft/providers/` |
| Layer 4: Timeline, render, and storage infrastructure | Atomic transactions, revisioning, idempotency, V1/V2 renderers, incremental cache, browser isolation, QA, job worker | `src/vidcraft/timeline/`, `src/vidcraft/storage/`, `src/vidcraft/render/`, `src/vidcraft/preview/`, `src/vidcraft/codevideo/`, `src/vidcraft/platforms/` |

Core invariants preserved across all phases: `timeline.json` canonical state, rational integer frame clock (`{fps_num, fps_den}`), `base_revision` optimistic locking, `request_id` idempotency, `dry_run` previewing, immutable originals, license-by-design provenance, strict QA gates, browser isolation, and non-blocking background jobs.

---

## Features to Defer (Scope Discipline)

New investment is paused on the following areas unless required for stability fixes within an active phase (existing features are never deleted):

- Advanced 3D Product Orbit authoring expansion.
- GLB 3D catalog expansion.
- Advanced 3D camera lighting systems.
- Additional niche stock asset providers.
- Specialized standalone photo/image editing expansion.
- Advanced multicam automation.
- Experimental renderer expansion without benchmark/parity evidence.
- Template/plugin marketplaces.
- Cloud collaboration.
- Full traditional desktop NLE UI.

---

## Milestones and Dependencies

| Milestone | Phases | Goal |
|---|---|---|
| Milestone 1: Ready to Try | `P00`, `P01`, `P02` | Verified baseline, clear product presentation, 1-command onboarding |
| Milestone 2: Ready to Create | `P03`, `P04`, `P05` | Low-friction Simple MCP mode, template/brand kit system, visual Studio review UI |
| Milestone 3: Creator Automation | `P06`, `P07`, `P08`, `P09` | Transcript editing, Podcast-to-Shorts + auto reframe, creative automation, QA & render performance |
| Milestone 4: Professional and Ecosystem | `P10`, `P11`, `P12` | Versioning/handoff, cross-platform hardening & release, optional ecosystem expansion |

```
P00 -> P01, P02, P03, P09
P03 -> P04, P05
P03, P04 -> P06
P04, P05 -> P08
P05, P06 -> P07
P05, P09 -> P10
P11 applies continuously across milestones and performs final release validation
P12 requires P11 completion plus demand evidence
```

---

## Phase P00

- **Phase ID**: `P00`
- **Title**: Baseline Audit and Benchmark Infrastructure
- **Product objective**: Establish an evidence-backed engineering, UX, MCP, and performance baseline on the Wave 13 development branch before modifying creator-facing behavior.
- **User stories**:
  - As a maintainer, I want a verified inventory of what exists across Wave 12/13 so we do not duplicate existing systems.
  - As a performance engineer, I want reproducible cold/warm MCP and render benchmarks in machine-readable JSON to measure improvements in P01-P11.
- **Current implementation**: Existing benchmarks under `bench/` (`bench_1080p.py`, `bench_wave13_preview.py`, `bench_wave13_incremental.py`, `bench_wave13_tts.py`, `eval_wave13_autonomous.py`, `mcp_trace_proxy.py`), `docs/STATUS.md`, `docs/BENCHMARKS.md`, and Wave 13 engineering reports on `feat/wave13-production`.
- **Problems**: No unified Creator Experience roadmap, no feature-level gap inventory mapped to P01-P12, no single MCP-stdio creator latency/schema benchmark, and no consolidated baseline audit of technical debt and UX friction.
- **What to fix**: Consolidate knowledge across Wave 12/13 reports and live code inspection; surface hidden bugs (such as corrupt-media ingest recording `probe_error` silently) as tracked audit findings without premature production rewrites.
- **What to add**: `docs/VIDCRAFT_PLAN.md`, `docs/VIDCRAFT_PROGRESS.md`, `docs/engineering/CREATOR_FEATURE_INVENTORY.md`, `docs/engineering/CREATOR_BASELINE_AUDIT.md`, `tests/fixtures/creator_fixtures.py`, `bench/bench_creator_baseline.py`, and `tests/test_creator_p00_baseline.py`.
- **What to simplify**: Centralize fixture generation for P00+ tests via one deterministic FFmpeg/Pillow/NumPy factory instead of ad-hoc fixture scripts.
- **What to remove or defer**: Defer all production behavior changes and refactors to P01-P10.
- **Technical approach**: Read-only AST/MCP/CLI/architecture audit combined with live MCP stdio benchmark instrumentation and deterministic fixture verification.
- **Existing modules to reuse**: `vidcraft.mcp.server`, `vidcraft.mcp.tools.*`, `vidcraft.config.diagnostics`, `vidcraft.app.service`, `vidcraft.timeline.transaction`, `vidcraft.render.captions`, `vidcraft.media.probe`.
- **Expected file/module impact**: `docs/VIDCRAFT_PLAN.md`, `docs/VIDCRAFT_PROGRESS.md`, `docs/engineering/CREATOR_FEATURE_INVENTORY.md`, `docs/engineering/CREATOR_BASELINE_AUDIT.md`, `tests/fixtures/creator_fixtures.py`, `bench/bench_creator_baseline.py`, `tests/test_creator_p00_baseline.py`.
- **Dependencies**: None.
- **Implementation checklist**:
  - [x] Select and verify development baseline branch (`feat/wave13-production` @ `164bba5` -> `feat/creator-experience-p00`).
  - [x] Create `docs/VIDCRAFT_PLAN.md` (P00-P12) and `docs/VIDCRAFT_PROGRESS.md`.
  - [x] Create `docs/engineering/CREATOR_FEATURE_INVENTORY.md` and `docs/engineering/CREATOR_BASELINE_AUDIT.md`.
  - [x] Measure live MCP schema footprint (`42` tools, `64,017` bytes) and architecture coupling.
  - [x] Create deterministic reusable fixtures (`tests/fixtures/creator_fixtures.py`).
  - [x] Create and run `bench/bench_creator_baseline.py` outputting machine-readable JSON.
  - [x] Create and run `tests/test_creator_p00_baseline.py` covering E2E success and failure workflows.
- **Unit tests**: Fixture validation (`test_p00_deterministic_fixtures`), failure workflow integrity checks (`test_p00_failure_workflows_preserve_integrity`).
- **Integration tests**: Quick benchmark harness test (`test_p00_creator_benchmark_harness_quick`).
- **End-to-end tests**: Full 11-step project create -> ingest -> dry-run/commit -> preview -> QA -> export -> ffprobe -> reopen persistence (`test_p00_baseline_e2e_workflow_and_persistence`).
- **Acceptance criteria**: All P00 documents created; live MCP surface and architecture audited with file/symbol evidence; benchmark runs cleanly and produces valid JSON; E2E success and failure tests pass; existing `ruff`, `mypy`, and core tests remain green.
- **Risks**: Test/benchmark runtime variability across machines; mitigated by relative cold/warm reporting and `--quick` mode for CI.
- **Rollback strategy**: All additions are isolated to docs, `tests/fixtures/`, `tests/test_creator_p00_baseline.py`, and `bench/bench_creator_baseline.py`; deleting or reverting the branch restores `164bba5` cleanly with zero production impact.
- **Definition of Done**: All 18 P00 acceptance checklist items verified and recorded in `docs/VIDCRAFT_PROGRESS.md`.

---

## Phase P00.1

- **Phase ID**: `P00.1`
- **Title**: Baseline Stabilization
- **Product objective**: Close P00 baseline reliability, MCP schema/description, preset consistency, and technical debt tracking gaps before user-facing work in P01.
- **User stories**:
  - As a creator or agent, I want invalid, empty, unsupported, or unreadable media rejected cleanly at ingest without corrupting my project manifest or leaving junk copies in `source/`.
  - As an AI Agent developer, I want every MCP tool description to accurately reflect its live schema and behavior.
- **Current implementation**: `app/assets.py:ingest_local`, `media/probe.py`, `mcp/server.py`, `presets/*.yaml` vs `src/vidcraft/resources/*.yaml`.
- **Problems**: Corrupt/empty/unsupported files could pass `ingest_local()` with `probe_error`; `effect_inspect` had an empty description and `director` omitted 4 actions; `presets/*.yaml` and `src/vidcraft/resources/*.yaml` lacked an automated parity check; technical debt lacked a formal register.
- **What to fix**: Validate extensions, empty files, FFprobe streams, and Pillow decodes before copying into `source/`; define explicit asset readiness states (`ready`, `registered`, `unverified`); block `unverified` assets in `qa.preflight`; fix `effect_inspect`, `asset_ingest`, and `director` descriptions; lock `presets/*.yaml` and `resources/*.yaml` consistency via tests; record formal technical debt register.
- **What to add**: `MediaProbeError` classification in `media/probe.py`, `strict_probe` + readiness metadata in `app/assets.py`, `UNVERIFIED_ASSET` block in `render/qa.py`, `tests/test_p00_1_stabilization.py`.
- **What to simplify**: Centralize extension classification, probe validation, and structured error envelopes in `app/assets.py` helpers.
- **What to remove or defer**: Defer architectural package splitting and `PatchIn.ops` overhaul to `P03`/`P09`.
- **Technical approach**: Pre-copy validation preserving backward compatibility for legacy `link`-mode Python callers while enforcing strict verification at the MCP `asset_ingest` boundary.
- **Existing modules to reuse**: `src/vidcraft/app/assets.py`, `src/vidcraft/media/probe.py`, `src/vidcraft/render/qa.py`, `src/vidcraft/mcp/server.py`, `src/vidcraft/resources/`.
- **Expected file/module impact**: `src/vidcraft/media/probe.py`, `src/vidcraft/app/assets.py`, `src/vidcraft/mcp/tools/project.py`, `src/vidcraft/render/qa.py`, `src/vidcraft/mcp/server.py`, `tests/test_p00_1_stabilization.py`.
- **Dependencies**: `P00`.
- **Implementation checklist**:
  - [x] Fix media ingest validation (`NOT_FOUND`, empty, corrupt, unsupported ext/codec, missing ffprobe, timeout) with zero junk copy and explicit `ready`/`registered`/`unverified` states.
  - [x] Audit and fix all 42 MCP tool descriptions (`effect_inspect`, `asset_ingest`, `director`).
  - [x] Verify `presets/*.yaml` and `src/vidcraft/resources/*.yaml` consistency with automated regression test.
  - [x] Document formal Technical Debt Register in `CREATOR_BASELINE_AUDIT.md`.
- **Unit tests**: Invalid media matrix (10 cases), MCP tool description non-empty & schema parity, YAML preset parity.
- **Integration tests**: `qa.preflight` blocking legacy `unverified` assets; existing `test_relink_hash.py` and `test_wave1_security.py` regressions.
- **End-to-end tests**: P00 baseline E2E + quick benchmark re-run.
- **Acceptance criteria**: All ingest failure cases return structured `DomainError` without junk copies or manifest pollution; 42/42 MCP tools have accurate descriptions; preset parity verified; technical debt register complete; zero regressions.
- **Risks**: Breaking legacy `link`-mode tests that pass synthetic non-video bytes; mitigated via `strict_probe=True` at MCP + `mode="copy"` while keeping legacy `link`-mode Python fallback explicitly marked `unverified`/`ready=False`.
- **Rollback strategy**: Revert P00.1 changes to `assets.py`, `probe.py`, `qa.py`, `project.py`, and `server.py`.
- **Definition of Done**: `tests/test_p00_1_stabilization.py`, `tests/test_creator_p00_baseline.py`, existing regressions, `ruff`, `mypy`, and benchmark re-run all pass.

---

## Phase P01

- **Phase ID**: `P01`
- **Title**: Product Presentation and First Impression
- **Product objective**: Make VidCraft immediately understandable to creators and AI-agent developers within seconds, backed by a compelling offline showcase demo and practical prompt library.
- **User stories**:
  - As a first-time creator, I want to understand what VidCraft creates in the first screen of `README.md` without decoding internal engine jargon.
  - As an AI-agent user, I want copy-pasteable prompts and real showcase workflows I can run immediately without API keys.
- **Current implementation**: `README.md` (139 lines, engineering-heavy), `cli.py` `demo` command (3 solid color PNGs -> 3s vertical MP4), `bench/demo_vertical_delivery.py`, `bench/demo_wave12_*.py`, `docs/STATUS.md`, `docs/MCP_WORKFLOW.md`.
- **Problems**: `README.md` leads with low-level MCP tool names and internal runtime details; `vidcraft demo` produces 3 flat color squares instead of showing captions, audio, and motion; no creator-oriented guide, prompt cookbook, or before/after showcase exists.
- **What to fix**: Reframe `README.md` to product-first value and workflow; upgrade `vidcraft demo` (while keeping a fast smoke option or preserving the 3-color smoke test) to produce an authentic clip with footage/graphics, Vietnamese/English captions, audio, and motion.
- **What to add**: Product-first `README.md`, Quickstart, Getting Started, `docs/CREATOR_GUIDE.md`, `docs/DEVELOPER_GUIDE.md`, 20 verified prompt examples, 5 showcase examples, `vidcraft demo` showcase output (verified via `ffprobe`), before/after comparison docs, use-case comparison table, troubleshooting guide, and plain-language capability matrix.
- **What to simplify**: Move deep internal flags (`VIDCRAFT_BROWSER_ISOLATION`, H2 slots, `review_token`) out of the primary README landing section into Developer Guide / MCP Workflow.
- **What to remove or defer**: Do not advertise unverified features (e.g., macOS support, unreleased Web Studio UI, or untested Pexels live paths) as ready.
- **Technical approach**: Reuse `bench/demo_vertical_delivery.py` and FFmpeg/Pillow generators to create an offline creator demo inside `vidcraft demo` (with `--smoke` preserving the legacy 3-color test); validate all doc links via automated link-check test.
- **Existing modules to reuse**: `src/vidcraft/cli.py` (`demo`), `bench/demo_vertical_delivery.py`, `src/vidcraft/render/ffmpeg_backend.py`, `src/vidcraft/render/subtitle_ass.py`.
- **Expected file/module impact**: `README.md`, `docs/CREATOR_GUIDE.md`, `docs/DEVELOPER_GUIDE.md`, `docs/PROMPTS.md`, `docs/SHOWCASE.md`, `docs/TROUBLESHOOTING.md`, `src/vidcraft/cli.py`, `tests/test_p01_docs_and_demo.py`.
- **Dependencies**: `P00`.
- **Implementation checklist**:
  - [ ] Rewrite `README.md` product-first with clear Install -> Edit -> Preview -> Export story.
  - [ ] Add `docs/CREATOR_GUIDE.md` and `docs/DEVELOPER_GUIDE.md`.
  - [ ] Add 20 ready-to-use prompts across Podcast/Shorts, Talking Head, Tutorial, Product, and Motion Graphics.
  - [ ] Add 5 showcase examples with before/after descriptions and use-case comparison table.
  - [ ] Upgrade `vidcraft demo` to generate offline footage + caption + audio + motion (retaining `--smoke` for the 3-color smoke check) and include instructions on reopening/editing the created demo project.
  - [ ] Add troubleshooting guide and creator-friendly capability matrix.
  - [ ] Verify all markdown relative links and run `ffprobe` on demo output.
- **Unit tests**: Markdown link integrity check across `README.md` and `docs/`, prompt/example schema sanity checks.
- **Integration tests**: `vidcraft demo --smoke` and full `vidcraft demo` CLI invocation with `ffprobe` validation (video + audio + duration + stream count).
- **End-to-end tests**: Run `vidcraft demo`, reopen generated project via `project_open`, modify caption via `timeline_patch`, and verify persistence.
- **Acceptance criteria**: First screen of `README.md` explains product value clearly; offline demo runs without API keys and passes `ffprobe`; all doc links resolve; user can reopen and edit the demo project.
- **Risks**: Demo render time exceeding 10s on slow hosts; mitigate by keeping demo 3-4s at 720p/1080p `veryfast` preset.
- **Rollback strategy**: Documentation and `cli.py` `demo` command are self-contained; revert commit or restore `--smoke` as default.
- **Definition of Done**: `tests/test_p01_docs_and_demo.py`, `ruff`, `mypy`, and core suite pass; `docs/VIDCRAFT_PROGRESS.md` updated to `DONE`.

---

## Phase P02

- **Phase ID**: `P02`
- **Title**: Installation and Onboarding
- **Product objective**: Replace multi-step manual dependency and MCP JSON setup with a single idempotent `vidcraft setup` command and actionable diagnostics.
- **User stories**:
  - As a developer, I want `vidcraft setup` to detect FFmpeg/libass/hardware and safely generate or merge my MCP client config with a backup.
  - As a non-technical creator, I want an interactive wizard with `Basic`, `Creator`, `Studio`, and `Custom` profiles that works without requiring Chromium, Node.js, or GPU for core editing.
- **Current implementation**: `vidcraft doctor` (`src/vidcraft/cli.py`), `src/vidcraft/config/diagnostics.py`, `src/vidcraft/config/manager.py`, `src/vidcraft/cli.py` `models` subcommand.
- **Problems**: No `vidcraft setup` command; users must hand-edit MCP client JSON (`claude_desktop_config.json`, Cursor, Codex, etc.); `vidcraft doctor` reports status without remediation steps; no workspace initialization wizard or hardware-based model recommendations.
- **What to fix**: Enhance `doctor` with actionable fix instructions per missing component; validate Windows and Unicode workspace paths during setup.
- **What to add**: `vidcraft setup` CLI command supporting `--interactive` / `--non-interactive`, `--profile basic|creator|studio|custom`, `--dry-run`, `--json`, workspace creation, MCP config generator with timestamped `.bak` backup and duplicate-entry prevention, MCP stdio self-verification probe, hardware-aware model recommendations, and error recovery guidance.
- **What to simplify**: Consolidate environment checks into shared `config/diagnostics.py` helpers consumed by both `doctor` and `setup`.
- **What to remove or defer**: Never auto-download large AI weights or overwrite client configs without explicit user consent or `--yes`.
- **Technical approach**: Build a pure planning/execution pipeline in `src/vidcraft/config/setup.py` with `dry_run` plan diffing, atomic config writes (`storage/atomic.py`), and JSON-RPC `initialize` verification for MCP client config.
- **Existing modules to reuse**: `src/vidcraft/config/diagnostics.py`, `src/vidcraft/config/manager.py`, `src/vidcraft/storage/atomic.py`, `src/vidcraft/cli.py`.
- **Expected file/module impact**: `src/vidcraft/config/setup.py`, `src/vidcraft/config/diagnostics.py`, `src/vidcraft/cli.py`, `tests/test_p02_setup.py`.
- **Dependencies**: `P00`.
- **Implementation checklist**:
  - [x] Implement profile definitions (`Basic`, `Creator`, `Studio`, `Custom`) where `Basic` requires only Python + FFmpeg + ffprobe.
  - [x] Implement interactive and non-interactive `vidcraft setup` with `--dry-run` and `--json`.
  - [x] Implement FFmpeg, ffprobe, codec, `libass`, hardware, font/Vietnamese, and Unicode/Windows path checks via unified `config/diagnostics.py` (`TD-03`).
  - [x] Implement atomic MCP config generator (`generic`, `opencode`, `codex`, `claude-code`, `cursor`, `vscode`, `claude-desktop`) with `.bak` backup and idempotent merge (no duplicate server entries).
  - [x] Implement MCP stdio connection self-test and hardware-aware model recommendations.
  - [x] Enhance `vidcraft doctor` (and `--json`) with actionable remediation hints.
  - [x] Measure setup, MCP handshake, and time-to-first-video (`bench/bench_creator_setup.py`).
- **Unit tests**: Config merge idempotency, backup creation, dry-run non-mutation, Unicode path handling, profile validation.
- **Integration tests**: `vidcraft setup --non-interactive --profile basic --json` in isolated temp home/workspace; `vidcraft doctor` failure hints when FFmpeg is mocked absent.
- **End-to-end tests**: Run `vidcraft setup` -> verify MCP stdio handshake -> run `vidcraft demo` and measure elapsed time-to-first-video.
- **Acceptance criteria**: Re-running `vidcraft setup` is idempotent with zero duplicate configs; `Basic` succeeds without Chromium/Node/GPU/AI models; `doctor` gives actionable fixes; core demo passes post-setup.
- **Risks**: Diverse MCP client config paths across OSes; mitigate by supporting explicit `--client` / `--config-path` targets and safe atomic backups.
- **Rollback strategy**: Remove `setup` subcommand registration and `config/setup.py`; existing `config/manager.py` and `doctor` remain intact.
- **Definition of Done**: Setup/doctor unit + integration + E2E tests pass, time-to-first-video measured, `docs/VIDCRAFT_PROGRESS.md` updated to `DONE`.

---

## Phase P03

- **Phase ID**: `P03`
- **Title**: Simple MCP and Agent Orchestration
- **Product objective**: Reduce MCP tool surface overhead (`42` tools, `64,017` bytes) and multi-step call friction by adding a curated `Simple Mode` (7-10 tools) alongside lossless `Full Mode`, session context, and unified VidCraft Skill routing.
- **User stories**:
  - As an AI Agent or developer, I want a compact 9-tool `Simple Mode` so my LLM wastes fewer context tokens and completes common edits in fewer calls.
  - As an advanced automation user, I want `Full Mode` to remain 100% backward compatible with all 42 tools.
- **Current implementation**: `src/vidcraft/mcp/server.py` exposes 42 tools (`64,017` bytes JSON payload); `skills/` contains 9 separate skills (`vidcraft-core-editing`, etc.); `director` alone has a 7,553-byte input schema.
- **Problems**: High context token cost per turn; agents must orchestrate `project_open` + `op_catalog` + `op_inspect` + `timeline_patch(dry_run)` + `timeline_patch(commit)` + `qa_inspect` + `render_export` + `job_get` manually; `effect_inspect` has no docstring; `app/review_evidence.py` couples `app` back to `mcp`.
- **What to fix**: Fix missing `effect_inspect` docstring; decouple `app/review_evidence.py` from `vidcraft.mcp` imports; add session-aware project context and structured `next_actions` / retry hints.
- **What to add**: Configurable MCP profile (`VIDCRAFT_MCP_MODE=simple|full`, default `full` preserving compatibility) exposing 10 curated Simple Mode tools (`video_project`, `video_media`, `video_edit`, `video_analyze`, `video_caption`, `video_preview`, `video_export`, `video_history`, `video_status`, `video_cancel`) mapped cleanly onto existing `app/` and `timeline/` services; primary `vidcraft` skill with conditional specialist skill loading.
- **What to simplify**: Collapse multi-step dry-run/commit, asset lookup, and job polling boilerplate inside the Simple Mode orchestrators while keeping `dry_run`, `base_revision`, `request_id` idempotency, rights policy, and QA intact.
- **What to remove or defer**: Do not remove any of the 42 existing tools in Full Mode.
- **Technical approach**: Parameterize `FastMCP` registration in `src/vidcraft/mcp/server.py` by mode (`simple` vs `full`); Simple Mode tools delegate directly to existing `app/`, `timeline/`, and `render/` services without bypassing transaction locks, idempotency, or QA.
- **Existing modules to reuse**: `src/vidcraft/mcp/server.py`, `src/vidcraft/mcp/tools/*`, `src/vidcraft/app/execution.py`, `src/vidcraft/timeline/transaction.py`, `src/vidcraft/storage/jobs.py`, `src/vidcraft/render/preflight_strict.py`.
- **Expected file/module impact**: `src/vidcraft/mcp/server.py`, `src/vidcraft/mcp/mode.py`, `src/vidcraft/mcp/simple_contracts.py`, `src/vidcraft/mcp/simple_tools.py`, `src/vidcraft/mcp/session.py`, `src/vidcraft/app/execution.py`, `src/vidcraft/app/review_evidence.py`, `skills/vidcraft/SKILL.md`, `tests/test_p03_simple_mcp.py`.
- **Dependencies**: `P00`.
- **Implementation checklist**:
  - [x] Implement server mode switch (`full` = 42 tools preserved; `simple` = 10 curated creator tools).
  - [x] Implement session state tracking active `project_id`, latest `revision`, proposals, and idempotency keys.
  - [x] Implement the 10 Simple Mode tools (`video_project`, `video_media`, `video_edit`, `video_analyze`, `video_caption`, `video_preview`, `video_export`, `video_history`, `video_status`, `video_cancel`) delegating to existing transactional core.
  - [x] Decouple `app/review_evidence.py` from `mcp` imports (`TD-01`) and add `effect_inspect` docstring.
  - [x] Add primary `skills/vidcraft/SKILL.md` with progressive specialist loading.
  - [x] Benchmark schema size and call count before/after (`bench/bench_creator_simple_mcp.py`).
- **Unit tests**: Simple Mode schema validation, session context tracking, retry idempotency, error envelopes, Full Mode backward compatibility (all 42 tools intact).
- **Integration tests**: MCP stdio integration test for both `simple` and `full` modes, job cancellation leaving timeline clean.
- **End-to-end tests**: Complete edit-preview-export flow over MCP stdio in Simple Mode comparing call count and schema bytes against P00 baseline (`42` tools / `64,017` bytes / `19` calls).
- **Acceptance criteria**: Simple workflow uses measurably fewer MCP calls and smaller schema bytes than P00 baseline; Full Mode backward compatibility passes 100%; retries never duplicate ops; cancel leaves no partial timeline state.
- **Risks**: Tool abstraction leaking edge-case errors; mitigate by preserving structured `DomainError` envelopes and `suggestions`.
- **Rollback strategy**: `VIDCRAFT_MCP_MODE=full` immediately restores the exact 42-tool baseline surface.
- **Definition of Done**: MCP stdio tests, benchmark before/after comparison, and skill validation pass; `docs/VIDCRAFT_PROGRESS.md` updated to `DONE`.

---

## Phase P04

- **Phase ID**: `P04`
- **Title**: Template Engine, Captions, and Brand Kit
- **Product objective**: Provide versioned, validated creator templates and persistent brand kits with crisp Vietnamese typography and safe zones across aspect ratios.
- **User stories**:
  - As a creator, I want to pick a template like "Talking Head Pro" or "Vietnamese Karaoke", apply my brand colors/logo/font once, and override parameters without creating duplicate tracks.
- **Current implementation**: `src/vidcraft/render/design_tokens.py` (`BrandKit`, `TextStyle`, `Color`, `CanvasSpec`), `src/vidcraft/render/subtitle_ass.py` (`Punchy`, `LowerThird`, `\kf` karaoke, `caption_fonts`), `src/vidcraft/render/layouts.py`, `src/vidcraft/resources/formats.yaml` (safe zones), `src/vidcraft/codevideo/primitives.py`.
- **Problems**: No versioned template schema/registry; only 2 ASS base styles (`Punchy`, `LowerThird`); no first-class `BrandKit` persistence on `Project`; no Vietnamese font fallback verification or auto-wrapping against safe zones; duplicate `presets/` vs `src/vidcraft/resources/` YAML files.
- **What to fix**: Deduplicate `presets/*.yaml` vs `src/vidcraft/resources/*.yaml` (single source of truth); enforce safe-zone caption wrapping so Vietnamese diacritics are never clipped or dropped.
- **What to add**: Versioned `TemplateSpec` schema & registry, template preview & validation, parameter overrides, idempotent re-application (replacing template-tagged layers cleanly), caption presets, font fallback chain for Vietnamese, audio/motion/palette presets, brand kit persistence (`brand_kit` in `project.json` + logo/watermark overlay), compatibility checks, and 10 production-tested templates (`Talking Head Pro`, `Viral Shorts`, `Podcast Clips`, `Vietnamese Karaoke`, `Clean Tutorial`, `Product Showcase`, `Cinematic Travel`, `Faceless Story`, `News Explainer`, `Corporate Minimal`).
- **What to simplify**: Unify `design_tokens.BrandKit` and project manifest `brand_kit` so templates consume one token contract.
- **What to remove or defer**: Defer user-authored third-party template SDK and marketplace to P12.
- **Technical approach**: Define declarative YAML/JSON `TemplateSpec` (`schema_version`, `supported_aspects`, `required_capabilities`, `params`, `fallback`) compiled into typed `timeline_patch` ops tagged with `template_instance_id` for clean updates/re-application.
- **Existing modules to reuse**: `src/vidcraft/render/design_tokens.py`, `src/vidcraft/render/subtitle_ass.py`, `src/vidcraft/domain/operations.py`, `src/vidcraft/app/narration.py`, `src/vidcraft/resources/`.
- **Expected file/module impact**: `src/vidcraft/templates/` (registry, schema, 10 built-in specs), `src/vidcraft/domain/models.py` (optional additive template metadata), `src/vidcraft/render/subtitle_ass.py`, `src/vidcraft/render/design_tokens.py`, `tests/test_p04_templates.py`.
- **Dependencies**: `P03`.
- **Implementation checklist**:
  - [x] Deduplicate YAML resource loading (`src/vidcraft/resources/` canonical).
  - [x] Implement versioned `TemplateSpec` schema, registry, compatibility check, and override validator.
  - [x] Implement Brand Kit persistence (colors, fonts, logo/watermark) and Vietnamese font fallback.
  - [x] Implement safe-zone caption wrapping and diacritic preservation checks.
  - [x] Implement all 10 templates with metadata, example inputs, preview output, and fallback behavior.
  - [x] Wire template application into `Simple Mode` (`video_style` / `video_create`) and `timeline_patch` cleanly with idempotent re-application.
- **Unit tests**: Template schema validation, idempotent re-apply without duplicate tracks/clips, Vietnamese diacritic + safe-zone bounding tests, compatibility fallback checks.
- **Integration tests**: Render all 10 templates across supported aspect ratios (`9:16`, `16:9`, `1:1`) with Vietnamese captions and brand logo.
- **End-to-end tests**: Create project -> apply template -> override params -> re-apply different template -> inspect PNG frame -> export MP4.
- **Acceptance criteria**: Vietnamese text renders with all diacritics intact inside safe zones; templates are editable; re-applying produces zero duplicate layers; project records template ID and version.
- **Risks**: Missing Vietnamese-capable fonts on minimal Linux containers; mitigate via explicit `DejaVu Sans` / `Noto Sans` / `Be Vietnam Pro` fallback chain and `qa` warning if missing.
- **Rollback strategy**: Additive template layer; existing timelines without `template_id` continue working untouched.
- **Definition of Done**: All 10 templates pass automated validation and render checks; `docs/VIDCRAFT_PROGRESS.md` updated to `DONE`.

---

## Phase P05

- **Phase ID**: `P05`
- **Title**: VidCraft Studio Web UI
- **Product objective**: Provide a lightweight, local-first browser review studio so creators can watch previews with audio, scrub timeline revisions, compare before/after versions, and leave frame-accurate comments for the AI Agent.
- **User stories**:
  - As a creator, I want to watch my draft video with audio, step frame-by-frame, see clips on a clean timeline, and click a frame to leave a revision comment for the AI Agent.
  - As an MCP-only user, I want the MCP server to work with zero frontend runtime dependency when Studio is not launched.
- **Current implementation**: `src/vidcraft/preview/transport.py` (loopback HTTP `/health`, `/stats`, `/frame` with bearer token), `cli.py` `preview-serve`, `src/vidcraft/storage/jobs.py`, `src/vidcraft/app/director_revision.py` (`CreativeReviewIn`, `load_creative_reviews`).
- **Problems**: `preview-serve` is headless PNG-only with no web UI, no audio playback, no timeline visualization, no revision comparison, and no interactive comment loop back to the agent.
- **What to fix**: Extend loopback `PreviewTransport` safely (keeping `127.0.0.1` binding + bearer token + path confinement) to serve the Studio static bundle, bounded preview video/audio streams, and typed comment/approval endpoints.
- **What to add**: Local dark-theme Studio Web UI (`vidcraft studio` CLI entrypoint) featuring HTML5 video player (play/pause, seek, frame stepping), read-only multi-layer timeline view, audio waveform display (reusing `renders/waves/*.png` or peak JSON), asset browser, live render progress + cancel button, revision history + before/after comparison, timestamp/frame comments persisted per revision for MCP agent reading, clip selection, approval workflow, export profile picker, keyboard shortcuts, and full loading/empty/error states.
- **What to simplify**: Keep Studio strictly as a review + comment + approve + export UI; do not build NLE drag-and-drop editing tools.
- **What to remove or defer**: Defer direct timeline mutation UI or cloud sync.
- **Technical approach**: Serve self-contained static HTML/CSS/JS (no heavy runtime node server required at user runtime) from `src/vidcraft/studio/` via an opt-in loopback server reusing `PreviewTransport`, `jobs.py`, and `director_revision.py` review storage.
- **Existing modules to reuse**: `src/vidcraft/preview/transport.py`, `src/vidcraft/preview/service.py`, `src/vidcraft/storage/jobs.py`, `src/vidcraft/app/director_revision.py`, `src/vidcraft/media/proxy.py`.
- **Expected file/module impact**: `src/vidcraft/studio/` (server routes + static frontend assets), `src/vidcraft/preview/transport.py`, `src/vidcraft/app/director_revision.py`, `src/vidcraft/cli.py`, `tests/test_p05_studio.py`.
- **Dependencies**: `P03`.
- **Implementation checklist**:
  - [x] Build loopback Studio API routes (projects, timeline summary, preview stream, waveforms, jobs/cancel, revisions/diff, comments, approve/export) with strict `127.0.0.1` + token security.
  - [x] Build dark-theme minimalist Studio frontend (video player priority, frame stepping, timeline view, keyboard shortcuts, responsive & accessible controls).
  - [x] Wire frame-pinned comments so MCP tools (`director` / `video_status`) read creator feedback directly.
  - [x] Implement before/after revision comparison view and export profile selector.
  - [x] Ensure `vidcraft.mcp.server` has zero dependency on Studio when Studio is off.
- **Unit tests**: Studio API auth/token rejection, path traversal denial, comment persistence schema, zero-import isolation from MCP core.
- **Integration tests**: Loopback HTTP tests for stream range requests, job progress/cancel, and comment round-trip to agent review tools.
- **End-to-end tests**: Managed Playwright browser tests verifying video playback controls, frame stepping, comment creation pinned to revision/frame, before/after toggle, and live render progress bar.
- **Acceptance criteria**: Preview plays with audio; comments bind to exact revision & frame and are readable by the agent; comparison matches selected revisions; Studio off leaves MCP untouched; Playwright browser tests pass.
- **Risks**: Browser media codec support (H.264/AAC in Chromium vs Playwright); validate exact `libx264` + `aac` profile compatibility in Playwright tests.
- **Rollback strategy**: Studio is an opt-in CLI/HTTP subsystem; disabling `vidcraft studio` leaves MCP and CLI editing completely unaffected.
- **Definition of Done**: API + Playwright browser tests pass, accessibility/responsive states verified, `docs/VIDCRAFT_PROGRESS.md` updated to `DONE`.

---

## Phase P06

- **Phase ID**: `P06`
- **Title**: Text-Based Editing and Intelligent Cleanup
- **Product objective**: Let creators edit video like a text document—cutting sentences, removing silences and Vietnamese/English filler words, and retiming captions while keeping original transcripts and undo history intact.
- **User stories**:
  - As a podcaster or talking-head creator, I want to delete filler words or off-topic sentences from the transcript and automatically ripple-cut video, audio, and captions in sync.
- **Current implementation**: `src/vidcraft/media/stt.py`, `src/vidcraft/media/align.py` (Faster Whisper forced alignment + repetition guard), `src/vidcraft/media/transcripts.py`, `src/vidcraft/media/transcript_search.py`, `src/vidcraft/domain/operations.py` (`remove_silence`, `ripple_delete`, `caption_words`), `src/vidcraft/render/scan.py`.
- **Problems**: No high-level transcript-to-timeline edit compiler (`delete_by_transcript`, `trim_sentence`); `remove_silence` exists as an op, but lacks natural pause/breath preservation controls; no filler word or repeated-sentence detector (Vietnamese + English); no automatic caption retiming helper across transcript edits; no subtitle translation workflow integration.
- **What to fix**: Ensure transcript edits operate on rational source-to-timeline mappings even after prior trims, splits, or speed changes; preserve low-confidence segments for human review rather than auto-deleting.
- **What to add**: Immutable source transcript + editable transcript revision view, transcript-to-timeline interval mapper (handling split/trimmed/speed-changed clips), `delete_by_transcript` / sentence-trimming ops or compiler, deterministic Vietnamese + English filler word detector, repeated sentence detector, natural-pause & breath-preserving silence cleanup, synchronized ripple edit + caption retiming, and subtitle translation workflow helper.
- **What to simplify**: Expose text-based cleanup cleanly via `video_edit` / `video_caption` in Simple Mode as well as typed `timeline_patch` ops.
- **What to remove or defer**: Never auto-delete low-confidence speech without explicit user review/confirmation.
- **Technical approach**: Build a pure rational mapping layer in `src/vidcraft/app/transcript_edit.py` converting transcript cue/word `start_ms..end_ms` ranges to current timeline frames via `Clip` source ranges (`src_in`, `src_out`, `speed`), emitting atomic `split_at` + `ripple_delete` + caption retime ops inside a standard `timeline_patch` transaction.
- **Existing modules to reuse**: `src/vidcraft/media/align.py`, `src/vidcraft/media/transcripts.py`, `src/vidcraft/media/transcript_search.py`, `src/vidcraft/domain/operations.py`, `src/vidcraft/timeline/transaction.py`, `src/vidcraft/render/scan.py`.
- **Expected file/module impact**: `src/vidcraft/app/transcript_edit.py`, `src/vidcraft/media/transcripts.py`, `src/vidcraft/domain/operations.py`, `src/vidcraft/mcp/tools/timeline.py`, `tests/test_p06_transcript_editing.py`.
- **Dependencies**: `P03`, `P04`.
- **Implementation checklist**:
  - [x] Preserve immutable raw transcript separately from editable transcript state.
  - [x] Implement rational source-to-timeline mapping supporting trimmed, split, and speed-adjusted clips.
  - [x] Implement deterministic Vietnamese & English filler-word and repeated-sentence detectors with confidence gating.
  - [x] Enhance silence removal with configurable natural-pause padding and breath-energy preservation.
  - [x] Implement synchronized video/audio/caption ripple cutting and preview.
  - [x] Implement subtitle translation attach/update workflow preserving timing.
- **Unit tests**: Transcript-to-timeline mapping on trimmed/split/speed clips, confidence threshold gating, Vietnamese filler detection, undo/revert restoration.
- **Integration tests**: Silence + filler cleanup on `speech_gaps.wav` fixture + video clip verifying synced audio/video/caption durations.
- **End-to-end tests**: Attach transcript -> inspect edits -> dry-run & commit transcript cut -> preview -> undo via `timeline_history` -> verify full restoration.
- **Acceptance criteria**: Original transcript never overwritten; transcript edits produce preview; video, audio, and captions remain synchronized; undo restores deleted sections; trimmed/split/speed timelines pass tests.
- **Risks**: Word timing drift on noisy audio; mitigate via `partial_alignment` warnings from `media/align.py` and confidence gates blocking auto-deletion.
- **Rollback strategy**: Standard `timeline_history` revert restores project state; `transcript_edit.py` is additive over existing `apply_ops`.
- **Definition of Done**: Unit, integration, and E2E tests pass on trimmed/split/speed timelines; `docs/VIDCRAFT_PROGRESS.md` updated to `DONE`.

---

## Phase P07

- **Phase ID**: `P07`
- **Title**: Podcast to Shorts and Auto Reframe
- **Product objective**: Deliver Flagship Workflow A: turn one long-form video into multiple editable, topic-coherent vertical shorts with smooth subject-aware framing and captions.
- **User stories**:
  - As a podcaster, I want to feed a 30-60 minute video and receive 3-5 scored, sentence-bounded vertical clip candidates with explanations and smooth reframing that I can tweak before exporting.
- **Current implementation**: `src/vidcraft/media/stt_chunks.py` (resumable chunked STT), `src/vidcraft/media/detect.py` (`reframe_windows` with YOLO optional), `src/vidcraft/media/motion_track.py` (classical Farneback/NCC), `src/vidcraft/media/footage.py` (shot boundaries/selection), `src/vidcraft/app/maintain.py` (`retarget_project`).
- **Problems**: Modules exist independently but no end-to-end Podcast-to-Shorts pipeline stitches them together; no topic segmentation, hook scoring, or deduplication across candidates; `reframe_windows` lacks smooth camera interpolation, multi-speaker switching, lost-subject handling, or split-screen fallback; no resumable batch short preview/export orchestration.
- **What to fix**: Harden `detect.py:reframe_windows` against subject loss and rapid camera jitter; ensure sentence-boundary clipping prevents mid-sentence cuts.
- **What to add**: Topic segmentation & highlight scoring engine (with human-readable `reason` per candidate and duplicate suppression), hook suggestion metadata, smooth crop/pan keyframe generator (`motion_add`) with active-speaker preference + split-screen fallback + manual framing override, non-destructive variant/project creation per short (never overwriting the original project), automatic Vietnamese/English captions, and resumable batch preview/export jobs.
- **What to simplify**: Expose as a single high-level workflow while emitting standard editable `Project` variants/branches.
- **What to remove or defer**: Never claim "guaranteed viral" scores; express candidate metrics strictly as transparent structural/hook signals.
- **Technical approach**: Reuse `stt_chunks.py` for long-form transcription, segment topics along sentence/pause boundaries, extract non-overlapping scored windows, generate vertical child projects/variants with smooth crop `MotionCurve` keyframes, and queue resumable batch jobs.
- **Existing modules to reuse**: `src/vidcraft/media/stt_chunks.py`, `src/vidcraft/media/detect.py`, `src/vidcraft/media/motion_track.py`, `src/vidcraft/media/footage.py`, `src/vidcraft/app/maintain.py`, `src/vidcraft/storage/jobs.py`.
- **Expected file/module impact**: `src/vidcraft/app/podcast_shorts.py`, `src/vidcraft/media/detect.py`, `src/vidcraft/media/footage.py`, `src/vidcraft/mcp/tools/director.py`, `tests/test_p07_podcast_shorts.py`.
- **Dependencies**: `P05`, `P06`.
- **Implementation checklist**:
  - [x] Implement resumable long-form transcription + topic segmentation + sentence-boundary snapping.
  - [x] Implement candidate scoring, hook suggestion, and overlap/duplicate prevention with explicit rationale.
  - [x] Implement smooth auto-reframe (`detect` + classical tracking fallback, active speaker selection, lost-subject smoothing, split-screen fallback, manual override).
  - [x] Implement non-destructive short candidate projects/variants with automatic captions.
  - [x] Implement resumable batch preview and batch export.
- **Unit tests**: Sentence boundary clamping, duplicate candidate suppression, multi-speaker/lost-subject/scene-change reframe fallback logic, resumable job state.
- **Integration tests**: Multi-scene / multi-subject synthetic video processed into >= 2 vertical short variants with valid crop keyframes and captions.
- **End-to-end tests**: Full Flagship Workflow A from long synthetic video -> candidate extraction -> variant review -> edit override -> batch export + `ffprobe` verification while original project stays untouched.
- **Acceptance criteria**: Original project unmodified; multiple candidates generated with reasons; no accidental mid-sentence cuts; multi-person/lost-subject/scene-change tests pass; batch export resumable.
- **Risks**: YOLO (`vision` extra) not installed on Basic setups; mitigate by falling back cleanly to classical `motion_track` / center-weighted crop when YOLO is absent.
- **Rollback strategy**: Feature lives in additive `app/podcast_shorts.py` orchestrator and creates separate variant projects; original project is never mutated.
- **Definition of Done**: Unit, integration, and Flagship Workflow A E2E tests pass; `docs/VIDCRAFT_PROGRESS.md` updated to `DONE`.

---

## Phase P08

- **Phase ID**: `P08`
- **Title**: Creative Automation
- **Product objective**: Deliver Flagship Workflows B and C with automated B-roll matching, beat-synced pacing, music ducking, SFX cues, and editable motion graphics presets that work offline first.
- **User stories**:
  - As a creator, I want AI to match relevant local B-roll, sync cuts to music beats, duck music automatically under speech, and drop in animated titles/lower-thirds/callouts that I can individually tweak afterwards.
- **Current implementation**: `src/vidcraft/media/semantic.py` (CLIP), `src/vidcraft/render/scan.py` (beats DSP), `src/vidcraft/domain/operations.py` (`set_ducking`), `src/vidcraft/codevideo/primitives.py` (W13-08 deterministic JS/TSX runtime + `scaffold_vcm_module`), `src/vidcraft/render/motion_graphics.py`, `src/vidcraft/providers/` (Keyless providers + Production Library).
- **Problems**: Beat detection (`media_scan` `beats`), semantic matching, ducking, and Code Video motion primitives are disconnected; non-browser fallback presets for titles/lower-thirds/callouts/progress bars are limited; no automated SFX cue placement or intro/outro preset library.
- **What to fix**: Prevent motion/graphic insertions from shifting adjacent timeline clips unintentionally; guarantee strict rights-policy/approval gates on any external provider downloads.
- **What to add**: Auto B-roll matcher (local footage/Production Library first, explicit approval gate for external HTTPS), beat-sync cut/transition aligner, automatic speech-driven music ducking preset, SFX suggestion & placement helper, and editable motion graphics presets (animated titles, lower thirds, callouts, progress bars, animated typography, logo animation, animated charts, intro/outro presets) with both FFmpeg/Pillow offline fallback and VCM Chromium enhancement.
- **What to simplify**: Expose common creative automation packages via high-level templates/presets rather than requiring raw VCM TSX authoring.
- **What to remove or defer**: Defer marketplace/community VCM packs to P12.
- **Technical approach**: Compose `media_scan(kinds=["beats"])`, `footage_search`, `set_ducking`, and `codevideo/primitives.py` + `motion_graphics.py` inside a deterministic planner emitting editable `timeline_patch` ops.
- **Existing modules to reuse**: `src/vidcraft/codevideo/primitives.py`, `src/vidcraft/render/motion_graphics.py`, `src/vidcraft/media/semantic.py`, `src/vidcraft/render/scan.py`, `src/vidcraft/providers/service.py`, `src/vidcraft/domain/edit_plan.py`.
- **Expected file/module impact**: `src/vidcraft/app/creative_auto.py`, `src/vidcraft/render/motion_graphics.py`, `src/vidcraft/codevideo/primitives.py`, `src/vidcraft/domain/edit_plan.py`, `tests/test_p08_creative_automation.py`.
- **Dependencies**: `P04`, `P05`.
- **Implementation checklist**:
  - [x] Implement offline-first B-roll matching and beat-synchronized cut alignment.
  - [x] Implement automatic speech-aware music ducking and SFX cue placement.
  - [x] Implement editable presets for titles, lower thirds, callouts, progress bars, kinetic typography, logo animation, animated charts, and intro/outro (with non-browser fallback).
  - [x] Enforce rights-policy/approval gates when external assets are suggested.
  - [x] Verify Flagship Workflows B and C end-to-end.
- **Unit tests**: Beat-alignment frame snapping, ducking envelope generation, offline fallback without Chromium, approval gate blocking unapproved downloads, timeline timing preservation.
- **Integration tests**: Render motion graphics presets via both offline Pillow/FFmpeg fallback and VCM Chromium path.
- **End-to-end tests**: Execute Flagship Workflow B (Raw Footage to Finished Video) and Flagship Workflow C (Prompt to Motion Graphics), verify element editability and `ffprobe` output.
- **Acceptance criteria**: Works offline with fallback when browser/cloud unavailable; never auto-downloads assets needing approval; every generated element remains editable; effects never shift unrelated clip timings.
- **Risks**: Browser isolation requirements on headless/minimal systems; mitigated by guaranteeing non-browser Pillow/FFmpeg presets for core graphics.
- **Rollback strategy**: Presets compile into standard `timeline_patch` ops; reverting or disabling `creative_auto.py` keeps core timeline/VCM untouched.
- **Definition of Done**: Flagship Workflows B and C pass automated E2E tests offline; `docs/VIDCRAFT_PROGRESS.md` updated to `DONE`.

---

## Phase P09

- **Phase ID**: `P09`
- **Title**: Creative QA and Render Performance
- **Product objective**: Ensure fast, deterministic, leak-free rendering and previewing with complete cache correctness, V1/V2 parity verification, and distinct technical vs creative QA checks.
- **User stories**:
  - As a creator, I want previews to match final exports accurately, never show stale cached frames after an edit, and catch issues like caption overflow or obstructed faces before I export.
- **Current implementation**: `src/vidcraft/render/qa.py`, `src/vidcraft/render/preflight_strict.py`, `src/vidcraft/render/incremental.py` (W13-03), `src/vidcraft/preview/evaluator.py` (W13-02), `src/vidcraft/app/review_evidence.py` (W13-07), `src/vidcraft/app/director_revision.py`.
- **Problems**: Creative QA checks (`caption_overflow`, `caption_readability`, `face_obstruction`, `safe_zone_violations`, `visual_consistency`, `excessive_transitions`, `shot_duration_review`, `audio_balance`, `broll_relevance`, `hook_review`) are incomplete or ad-hoc; V2 still routes several complex stacks (`blend != normal`, `>6` VCM, video `alpha` mattes) to `v1-preview`; cache invalidation edge cases across nested sequences/fonts/brand kits need continuous golden verification.
- **What to fix**: Harden cache key coverage for every project/asset/font/template mutation; ensure cancellation cleans up all child processes and temp files cleanly; verify V1/V2 parity before promoting any additional V2 paths.
- **What to add**: Structured Creative QA module clearly separated from Technical QA (`qa.py`), per-frame/timestamp diagnostics, expanded golden parity fixtures and benchmark comparisons (`bench/bench_creator_baseline.py` + `bench/bench_wave13_*`), explicit renderer/fallback telemetry, and optional opt-in agent vision review hooks (never auto-sending media to external clouds).
- **What to simplify**: Unify Technical QA + Creative QA + `inspect_evidence` reporting schema so Studio UI and MCP agents share one diagnostic model.
- **What to remove or defer**: Do not remove the V1 FFmpeg renderer; keep it as the reference baseline until full parity and performance proof exist.
- **Technical approach**: Extend `director_revision.py` / `review_evidence.py` with deterministic geometry/signal checks (safe-zone bbox overlap with face/YOLO boxes, subtitle line width vs canvas, audio LUFS/ducking balance, shot length variance) separate from `qa.py` blocking rules.
- **Existing modules to reuse**: `src/vidcraft/render/qa.py`, `src/vidcraft/render/preflight_strict.py`, `src/vidcraft/render/incremental.py`, `src/vidcraft/preview/evaluator.py`, `src/vidcraft/app/review_evidence.py`, `src/vidcraft/render/cache_keys.py`.
- **Expected file/module impact**: `src/vidcraft/render/creative_qa.py`, `src/vidcraft/render/cache_keys.py`, `src/vidcraft/render/qa.py`, `src/vidcraft/app/review_evidence.py`, `bench/bench_creator_baseline.py`, `tests/test_p09_qa_and_perf.py`.
- **Dependencies**: `P00`, `P05`.
- **Implementation checklist**:
  - [x] Implement deterministic Creative QA detectors (caption overflow, readability contrast, safe-zone, face obstruction, shot pacing, transition density, audio balance) separated from Technical QA.
  - [x] Audit and test cache invalidation across edits, font attachments, mattes, and nested sequences.
  - [x] Run V1/V2 pixel and audio parity benchmarks and record renderer/fallback metadata.
  - [x] Verify memory bounds, cancellation cleanup, and FD leaks under load.
- **Unit tests**: Cache key invalidation matrix, deterministic Creative QA detectors (overflow, safe zone, face box collision, audio clipping/imbalance).
- **Integration tests**: V1 vs V2 parity comparisons on golden fixtures, cancel-and-cleanup process/temp verification.
- **End-to-end tests**: Edit -> verify stale cache never served -> run Technical + Creative QA -> benchmark preview/export latency against P00 baseline.
- **Acceptance criteria**: Golden fixtures and comparative benchmarks exist; renderer/fallback telemetry included; frame/timestamp diagnostics reported; zero stale cache hits after edits; output quality (CRF/fps/pix_fmt) preserved.
- **Risks**: False-positive creative warnings annoying users; mitigate by labeling creative findings as `advisory` separate from technical `block`/`fail`.
- **Rollback strategy**: Creative QA is advisory and isolated in `creative_qa.py`; V1 renderer remains default reference fallback.
- **Definition of Done**: Parity, cache invalidation, Creative QA, and benchmark regression tests pass; `docs/VIDCRAFT_PROGRESS.md` updated to `DONE`.

---

## Phase P10

- **Phase ID**: `P10`
- **Title**: Advanced Versioning and Project Handoff
- **Product objective**: Enable safe creative experimentation with non-destructive branches, A/B visual/timeline diffs, multi-platform variants (TikTok, Shorts, Reels), and verified portable project handoffs.
- **User stories**:
  - As a creator or agency editor, I want to branch a cut for TikTok vs YouTube Shorts, compare revisions visually, copy updated captions across variants without touching audio, and hand off a validated portable ZIP.
- **Current implementation**: `src/vidcraft/storage/store.py` (`branch_project`, `revert_project`, `list_revisions`), `src/vidcraft/app/maintain.py` (`package_project`, `relink_project`, `project_health`, `retarget_project`), `src/vidcraft/app/director_revision.py` (`compute_region_diff`).
- **Problems**: Branching creates snapshots/labels but lacks full independent variant workflows, structured timeline diffing, selective cross-variant application (e.g., sync captions without altering audio), dedicated TikTok/Shorts/Reels safe-area profiles, structured missing-media/delivery reports, and end-to-end portable ZIP validation.
- **What to fix**: Strengthen cross-workspace relink UX and missing-media diagnostics in `relink_project` / `project_health`.
- **What to add**: Named snapshots & independent non-destructive variants, timeline diff + visual frame diff + A/B comparison support, selective change application (e.g., captions-only sync), TikTok/Shorts/Reels delivery/safe-zone profiles, structured missing-media & delivery reports, and portable project validation on open/package.
- **What to simplify**: Unify snapshot/branch/variant metadata cleanly inside `.vidcraft/project.json` while remaining backward compatible with legacy saved projects.
- **What to remove or defer**: Never auto-merge conflicting branches; surface conflicts explicitly.
- **Technical approach**: Extend `storage/store.py` variant metadata (additive optional fields, preserving existing `.vidcraft/timeline.json` and `snapshots/`), add deterministic timeline diff + selective op projection in `app/variants.py`, and add portable validation checks in `app/maintain.py`.
- **Existing modules to reuse**: `src/vidcraft/storage/store.py`, `src/vidcraft/app/maintain.py`, `src/vidcraft/app/director_revision.py`, `src/vidcraft/resources/formats.yaml`.
- **Expected file/module impact**: `src/vidcraft/app/variants.py`, `src/vidcraft/storage/store.py`, `src/vidcraft/app/maintain.py`, `src/vidcraft/resources/formats.yaml`, `tests/test_p10_versioning_handoff.py`.
- **Dependencies**: `P05`, `P09`.
- **Status**: `DONE` on Linux (`tests/test_p10_versioning_handoff.py`; see `docs/VIDCRAFT_PROGRESS.md`).
- **Implementation checklist**:
  - [x] Implement independent non-destructive project variants and named snapshots.
  - [x] Implement timeline diff, visual A/B diff, and selective change application (caption sync preserving audio).
  - [x] Add TikTok, YouTube Shorts, and Instagram Reels profiles with platform safe zones.
  - [x] Add structured missing-media, relink, delivery, and portable-validation reports.
  - [x] Verify backward compatibility against existing saved Wave 1-13 project fixtures.
- **Unit tests**: Timeline diffing, conflict refusal on auto-merge, selective caption transfer preserving audio tracks, legacy project schema loading.
- **Integration tests**: Package project ZIP -> extract in clean workspace -> validate -> relink moved external footage -> export.
- **End-to-end tests**: Create two independent variants -> edit captions on A -> selectively sync captions to B (audio untouched) -> revert A -> package & reopen in clean workspace.
- **Acceptance criteria**: Variants edit independently; prior snapshots restore cleanly; caption sync leaves audio untouched; packaged handoff opens cleanly in a fresh workspace; legacy projects remain compatible.
- **Risks**: Corrupting legacy projects during schema migration; mitigate with strictly additive optional fields and read-only legacy tests.
- **Rollback strategy**: Variant metadata is additive; fallback reads `.vidcraft/timeline.json` directly as before.
- **Definition of Done**: Versioning, selective sync, handoff, and legacy compatibility tests pass; `docs/VIDCRAFT_PROGRESS.md` updated to `DONE`.

---

## Phase P11

- **Phase ID**: `P11`
- **Title**: Cross-Platform Hardening and Release
- **Product objective**: Validate every flagship workflow, installer flow, failure mode, and platform (Linux, Windows, and macOS if available) with real evidence before any release claim.
- **User stories**:
  - As a maintainer, I want verified multi-OS test evidence, human usability and Vietnamese speech quality evaluation, and accurate release/migration/rollback docs so users get a reliable release.
- **Current implementation**: `.github/workflows/ci.yml` (Linux/Windows core + 4 Linux integration shards + manual Windows dispatch), `tests/test_wave13_windows_security.py`, `bench/eval_wave13_speech.py` (synthetic speech only).
- **Problems**: Wave 13 commits have not yet passed native Windows CI; macOS is `NOT_VERIFIED`; human usability and real Vietnamese natural speech evaluations have not been executed; fresh install/upgrade/uninstall/low-resource tests are incomplete.
- **What to fix**: Resolve any platform regressions surfaced on Windows CI, Unicode path handling, or low-resource environments.
- **What to add**: Fresh install/upgrade/uninstall verification scripts, dependency-failure/missing-media/long-running-job stress runs, low-resource checks, human usability evaluation notes, natural Vietnamese speech evaluation (separate from synthetic Whisper stress), full doc audit, release notes, known limitations, migration guide, and rollback guide; continuous milestone verification gates executed after Milestones 1, 2, and 3 as well as final sign-off.
- **What to simplify**: Standardize CI/local verification matrix commands.
- **What to remove or defer**: Never claim OS support or test pass status for any platform not actually executed.
- **Technical approach**: Execute milestone-gated verification packs on Linux (and native Windows CI / macOS where hardware/runners exist), logging exact commit SHAs, OS versions, and raw results in `docs/VIDCRAFT_PROGRESS.md` and release reports.
- **Existing modules to reuse**: `.github/workflows/ci.yml`, `.github/scripts/test_shard.py`, `bench/soak_wave13_longform.py`, `bench/eval_wave13_speech.py`, `bench/bench_creator_baseline.py`.
- **Expected file/module impact**: `.github/workflows/ci.yml`, `docs/RELEASE_NOTES.md`, `docs/MIGRATION_GUIDE.md`, `docs/ROLLBACK_GUIDE.md`, `docs/STATUS.md`, `tests/test_p11_hardening.py`.
- **Dependencies**: Applied incrementally after every milestone (`M1`, `M2`, `M3`) and completed for overall release acceptance after `P10`.
- **Status**: `PARTIAL` (Linux hardening, offline fresh-wheel smoke, and release docs verified; native Windows CI, macOS, human usability, natural Vietnamese speech, true version upgrade, low-resource checks, and full Flagship A/B/C E2E remain `NOT_VERIFIED`/open — see `docs/VIDCRAFT_PROGRESS.md`).
- **Implementation checklist**:
  - [ ] Validate all 3 flagship workflows end-to-end on Linux (and Windows CI / macOS if runner available). *(Blocked on missing P06/P08 dependencies in this worktree; Windows CI/macOS `NOT_VERIFIED`.)*
  - [ ] Run fresh install, upgrade, uninstall, dependency-failure, missing-media, Unicode-path, long-running-job, and low-resource tests. *(Linux fresh offline wheel build/install/uninstall, dependency/missing-media failure injection, Unicode-path, and job cancel/recovery verified; true version upgrade and low-resource limits remain open.)*
  - [ ] Conduct human usability evaluation and consented natural Vietnamese speech evaluation. *(`NOT_VERIFIED`.)*
  - [x] Audit all docs against verified behavior and publish Release Notes, Known Limitations, Migration Guide, and Rollback Guide.
- **Unit tests**: Path encoding/Unicode, upgrade/migration compatibility, failure injection checks.
- **Integration tests**: Fresh wheel install + setup + demo in clean isolated venv; long-running job cancellation & recovery.
- **End-to-end tests**: Full runs of Flagship Workflows A, B, and C across verified platforms.
- **Acceptance criteria**: Truthful per-OS verification matrix with zero unverified claims; all 3 flagship workflows pass E2E; documentation audit clean; release/migration/rollback guides complete.
- **Risks**: Lack of native macOS or Windows runner locally; mitigate by keeping Windows CI checks in GitHub Actions and marking unrun environments `NOT_VERIFIED`.
- **Rollback strategy**: Documented per-release rollback guide and pinned previous release tags.
- **Definition of Done**: All milestone hardening gates and final release docs verified; `docs/VIDCRAFT_PROGRESS.md` updated to `DONE`.

---

## Phase P12

- **Phase ID**: `P12`
- **Title**: Optional Ecosystem Expansion
- **Product objective**: Evaluate and selectively introduce community/ecosystem extensions only after core creator workflows (`P00`-`P11`) are stable and demand is backed by evidence.
- **User stories**:
  - As an ecosystem developer, I want a documented, sandboxed SDK to author and share templates or plugins without risking core stability or security.
- **Current implementation**: Deferred (`NOT_STARTED`).
- **Problems**: Opening an extension ecosystem before core MCP, templates, Studio UI, and cross-platform stability are mature creates high maintenance cost and security surface.
- **What to fix**: Not applicable until P11 sign-off.
- **What to add**: Only gated proposals with documented user need, evidence, technical design, maintenance cost, performance budget, acceptance criteria, and rollback plan across candidate areas: Template SDK, Community template gallery, Plugin SDK, additional providers, background removal, AI dubbing, advanced multicam, advanced 3D, additional rendering backends, community ecosystem, template marketplace.
- **What to simplify**: Enforce strict manifest/sandbox contracts on any future SDK.
- **What to remove or defer**: All P12 items remain deferred during P00-P11.
- **Technical approach**: RFC-first gating per proposal before any implementation PR.
- **Existing modules to reuse**: `src/vidcraft/providers/registry.py`, `src/vidcraft/ai/registry.py`, `src/vidcraft/codevideo/trust.py`, `src/vidcraft/templates/`.
- **Expected file/module impact**: `docs/rfcs/` (future proposals only).
- **Dependencies**: `P11` plus documented user demand evidence.
- **Status**: `DEFERRED` (no marketplace/plugin/template SDK built; RFC gating framework and `DEFERRED` template added in `docs/rfcs/README.md` and `docs/rfcs/RFC-0000-template.md`).
- **Implementation checklist**:
  - [ ] Confirm P11 `DONE` and core workflows stable. *(P11 remains `PARTIAL`; gate intentionally open.)*
  - [ ] Author RFC with user need, evidence, design, maintenance cost, perf budget, acceptance, and rollback plan per item. *(Framework + template shipped; per-proposal RFCs stay `DEFERRED` until demand evidence and P11 sign-off.)*
- **Unit tests**: Per-RFC requirement.
- **Integration tests**: Per-RFC requirement.
- **End-to-end tests**: Per-RFC requirement.
- **Acceptance criteria**: Every proposed expansion has an approved design RFC with cost, budget, and rollback plan before code lands.
- **Risks**: Scope creep and unmaintained plugins; mitigated by RFC gate.
- **Rollback strategy**: Feature-flagged plugins/SDKs disabled independently of core.
- **Definition of Done**: Approved RFCs implemented and verified per feature, or formally deferred.

# VidCraft Creator Feature Inventory (P01-P12)

Baseline commit: `164bba5` (`feat/wave13-production`, descendant of `master` `a4fd26c`).
Classification definitions:
- `EXISTING`: Core capability exists with tests, docs, and verified runtime behavior for its scope.
- `PARTIAL`: Core building blocks exist, but creator-level integration, UX, or edge-case behavior is incomplete.
- `MISSING`: Feature or workflow does not exist in the codebase.
- `UNVERIFIED`: Code/tests exist, but runtime behavior on target platform or real-world input is unverified.

Notice the five-column verification legend used in the summary table: `Impl` (code exists), `Test` (automated tests exist), `Docs` (documented), `E2E` (complete user workflow wired), `Runtime` (verified execution on this baseline).

## Verification Coverage Matrix by Phase Area

| Area | Impl | Test | Docs | E2E | Runtime | Overall Status |
|---|---|---|---|---|---|---|
| P01 Presentation & Demo | Existing | Existing | Existing | Existing | Verified (Linux) | `EXISTING` |
| P02 Setup & Onboarding | Existing | Existing | Existing | Existing | Verified (Linux) | `EXISTING` |
| P03 Simple MCP & Agent UX | Partial | Existing (42-tool) | Existing | Partial | Verified (42-tool stdio) | `PARTIAL` |
| P04 Templates, Captions & Brand Kit | Existing | Existing (`test_p04_templates.py`) | Existing (`STUDIO.md`/progress) | Existing | Verified (Linux) | `EXISTING` |
| P05 Studio Web UI | Existing (`studio/`) | Existing (`test_p05_studio.py` + Playwright) | Existing (`STUDIO.md`) | Existing | Verified (Linux) | `EXISTING` |
| P06 Text-Based Editing | Existing | Existing | Existing | Existing | Verified (Linux) | `DONE` |
| P07 Podcast to Shorts & Reframe | Existing | Existing | Existing | Existing | Verified (Linux) | `DONE` |
| P08 Creative Automation | Partial | Partial | Partial | Missing | Partial | `PARTIAL` |
| P09 Creative QA & Render Perf | Partial | Existing (V1/V2/Inc) | Existing | Partial | Verified (Linux) | `PARTIAL` |
| P10 Versioning & Handoff | Existing | Existing (`test_p10_versioning_handoff.py`) | Existing | Existing | Verified (Linux) | `EXISTING` |
| P11 Cross-Platform & Release | Existing (P11 hardening) | Existing (Linux) | Existing (release/migration/rollback) | Partial | `PARTIAL` (Linux verified; Win/macOS/Human `NOT_VERIFIED`) | `PARTIAL` |
| P12 Ecosystem Expansion | Missing (deferred) | RFC gate test only | RFC gate + template | Missing (deferred) | N/A | `DEFERRED` |

---

## Detailed Feature Inventory

### P01: Product Presentation and First Impression

| Field | Detail |
|---|---|
| **Feature ID** | `P01-01` |
| **Name** | Product-first README, Creator Guide, Developer Guide & Prompt Cookbook |
| **Related phase** | `P01` |
| **Current status** | `EXISTING` |
| **Existing modules** | `src/vidcraft/app/showcase.py` (shared showcase workflows) |
| **Existing MCP tools** | N/A |
| **Existing CLI commands** | N/A |
| **Existing tests** | `tests/test_p01_presentation_and_demo.py` (links + showcase reproduction), `tests/test_expansion_skills.py` |
| **Documentation references** | `README.md`, `docs/CREATOR_GUIDE.md`, `docs/DEVELOPER_GUIDE.md`, `docs/PROMPTS.md`, `docs/SHOWCASE.md`, `docs/TROUBLESHOOTING.md`, `docs/CAPABILITIES.md` |
| **Limitations** | Bilingual prompts verify underlying MCP operations; natural-language behavior varies by external AI client |
| **Missing requirements** | None for P01 scope |
| **Recommended action** | Maintain docs alongside P02-P11 changes |
| **Priority** | `P1` |

| Field | Detail |
|---|---|
| **Feature ID** | `P01-02` |
| **Name** | Offline Rich Demo (`vidcraft demo` + `--smoke`) |
| **Related phase** | `P01` |
| **Current status** | `EXISTING` |
| **Existing modules** | `src/vidcraft/app/demo.py`, `src/vidcraft/cli.py` (`demo`), `bench/demo_vertical_delivery.py` |
| **Existing MCP tools** | N/A |
| **Existing CLI commands** | `vidcraft demo`, `vidcraft demo --smoke` |
| **Existing tests** | `tests/test_p01_presentation_and_demo.py`, `tests/test_golden_m1.py`, `tests/test_creator_p00_baseline.py` |
| **Documentation references** | `README.md`, `docs/CREATOR_GUIDE.md` |
| **Limitations** | Uses procedural editorial visuals and stereo audio bed so no network, API key, or AI weights are needed |
| **Missing requirements** | None for P01 scope |
| **Recommended action** | Re-use demo project reopening workflow for P02 setup verification |
| **Priority** | `P1` |

### P02: Installation and Onboarding

| Field | Detail |
|---|---|
| **Feature ID** | `P02-01` |
| **Name** | Unified `vidcraft setup` Onboarding & Profile Installer |
| **Related phase** | `P02` |
| **Current status** | `EXISTING` |
| **Existing modules** | `src/vidcraft/config/setup.py`, `src/vidcraft/config/mcp_clients.py`, `src/vidcraft/config/manager.py`, `src/vidcraft/config/schema.py`, `src/vidcraft/config/diagnostics.py`, `src/vidcraft/settings.py`, `src/vidcraft/cli.py` |
| **Existing MCP tools** | `settings_status`, `settings_capabilities`, `settings_provider_test` |
| **Existing CLI commands** | `vidcraft setup`, `vidcraft doctor [--json]`, `vidcraft diagnostics`, `vidcraft settings-status`, `vidcraft models` |
| **Existing tests** | `tests/test_p02_setup.py`, `tests/test_settings.py`, `tests/test_wave13_mcp_clients.py` |
| **Documentation references** | `README.md`, `docs/INSTALLATION.md`, `docs/CREATOR_GUIDE.md`, `docs/CAPABILITIES.md`, `docs/GPU_SETUP.md` |
| **Limitations** | Verified on Linux (`x86_64`); native Windows Wave 13+ CI and macOS remain `UNVERIFIED` (`P11`). Packaged PyPI distribution is not published yet (source checkout via `uv sync`). External GUI apps (`cursor`, `vscode`, `claude-desktop`) are format/merge-tested in temp directories rather than GUI-driven |
| **Missing requirements** | Native Windows and macOS CI validation (`P11`) |
| **Recommended action** | Maintain client adapters and run native Windows/macOS CI checks in `P11` |
| **Priority** | `P0` |

| Field | Detail |
|---|---|
| **Feature ID** | `P02-02` |
| **Name** | Actionable Diagnostics (`vidcraft doctor` & unified `diagnostics`) |
| **Related phase** | `P02` |
| **Current status** | `EXISTING` |
| **Existing modules** | `src/vidcraft/config/diagnostics.py` (single source of truth), `src/vidcraft/cli.py` (`doctor_cmd`), `src/vidcraft/mcp/tools/settings_tools.py` |
| **Existing MCP tools** | `settings_capabilities` |
| **Existing CLI commands** | `vidcraft doctor [--json]`, `vidcraft-doctor`, `vidcraft diagnostics` |
| **Existing tests** | `tests/test_p02_setup.py`, `tests/test_settings.py`, `tests/test_wave1_videocorrect.py` |
| **Documentation references** | `README.md`, `docs/INSTALLATION.md`, `docs/TROUBLESHOOTING.md`, `CONTRIBUTING.md` |
| **Limitations** | Hardware GPU probe (`nvidia-smi` + runtime NVENC/QSV test) and `fc-list` Vietnamese font inspection reflect Linux host; `TD-03` duplication resolved |
| **Missing requirements** | None for `P02` scope |
| **Recommended action** | Reuse `diagnostics.inspect_environment` in `P03` and `P09` |
| **Priority** | `P1` |

### P03: Simple MCP and Agent Orchestration

| Field | Detail |
|---|---|
| **Feature ID** | `P03-01` |
| **Name** | Curated Simple MCP Mode (7-10 tools) vs Full Mode (42 tools) |
| **Related phase** | `P03` |
| **Current status** | `EXISTING` |
| **Existing modules** | `src/vidcraft/mcp/server.py`, `src/vidcraft/mcp/mode.py`, `src/vidcraft/mcp/simple_contracts.py`, `src/vidcraft/mcp/simple_tools.py`, `src/vidcraft/mcp/session.py`, `src/vidcraft/app/execution.py` |
| **Existing MCP tools** | Full Mode (`42` tools, default) and Simple Mode (`10` curated tools: `video_project`, `video_media`, `video_edit`, `video_analyze`, `video_caption`, `video_preview`, `video_export`, `video_history`, `video_status`, `video_cancel`) |
| **Existing CLI commands** | `python -m vidcraft.mcp.server [--mode simple|full]`, `vidcraft mcp [--mode simple|full]`, `vidcraft setup --mcp-mode simple|full` |
| **Existing tests** | `tests/test_p03_simple_mcp.py`, `tests/test_wave13_mcp_clients.py`, `tests/test_wave6_mcp_proof.py` |
| **Documentation references** | `docs/SIMPLE_MCP.md`, `docs/MCP_MODES.md`, `docs/AGENT_WORKFLOWS.md`, `docs/MCP_WORKFLOW.md` |
| **Limitations** | In-memory Simple sessions reset on server restart (disk timelines stay intact and reopen via `video_project(action="open")`); 15-scenario workflow eval is deterministic contract verification rather than live cloud LLM eval |
| **Missing requirements** | None for `P03` scope; template/brand-kit extensions follow in `P04` |
| **Recommended action** | Maintain Full Mode lossless compat and extend Simple Mode cleanly with templates in `P04` |
| **Priority** | `P0` |

| Field | Detail |
|---|---|
| **Feature ID** | `P03-02` |
| **Name** | Unified Primary VidCraft Skill + Progressive Specialist Loading |
| **Related phase** | `P03` |
| **Current status** | `EXISTING` |
| **Existing modules** | `skills/vidcraft/SKILL.md` (primary router) + `skills/vidcraft-*/SKILL.md` (9 specialist packages) |
| **Existing MCP tools** | Works across Simple (`10` tools) and Full (`42` tools) |
| **Existing CLI commands** | N/A |
| **Existing tests** | `tests/test_expansion_skills.py`, `tests/test_wave6_evals.py` |
| **Documentation references** | `docs/SKILLS.md`, `docs/AGENT_WORKFLOWS.md` |
| **Limitations** | Skills reference verified tool surfaces; LLM compliance across third-party models not claimed beyond deterministic verification |
| **Missing requirements** | None for `P03` scope |
| **Recommended action** | Update `skills/vidcraft/SKILL.md` as templates/Studio UI ship in `P04`/`P05` |
| **Priority** | `P1` |

### P04: Template Engine, Captions, and Brand Kit

| Field | Detail |
|---|---|
| **Feature ID** | `P04-01` |
| **Name** | Versioned Template Schema, Registry & 10 Creator Templates |
| **Related phase** | `P04` |
| **Current status** | `EXISTING` (P04) |
| **Existing modules** | `src/vidcraft/templates/`, `src/vidcraft/render/design_tokens.py`, `src/vidcraft/render/layouts.py`, `src/vidcraft/resources/formats.yaml`, `src/vidcraft/codevideo/primitives.py` |
| **Existing MCP tools** | `project_create` (canvas profile only), `thumbnail` (template specs for stills only) |
| **Existing CLI commands** | None |
| **Existing tests** | `tests/test_expansion_design_tokens.py`, `tests/test_expansion_templates.py` (thumbnail templates only) |
| **Documentation references** | `docs/architecture/VIDCraft-MCP_MASTER_PLAN_v3.4_Editor_First.md` |
| **Limitations** | No video timeline template registry, no versioned template schema stored in `project.json`, no idempotent re-application, none of the 10 creator video templates exist |
| **Missing requirements** | Versioned `TemplateSpec`, registry, overrides, preview, compatibility check, fallback, and 10 creator templates |
| **Recommended action** | Build `src/vidcraft/templates/` reusing `design_tokens` and `timeline_patch` in P04 |
| **Priority** | `P1` |

| Field | Detail |
|---|---|
| **Feature ID** | `P04-02` |
| **Name** | Vietnamese Captions, Font Fallback, Safe Zones & Brand Kit |
| **Related phase** | `P04` |
| **Current status** | `EXISTING` (P04) |
| **Existing modules** | `src/vidcraft/templates/`, `src/vidcraft/render/subtitle_ass.py`, `src/vidcraft/render/design_tokens.py` (`BrandKit`), `src/vidcraft/app/assets.py` (`register_font_family`), `src/vidcraft/resources/formats.yaml` |
| **Existing MCP tools** | `timeline_patch` (`add_text`, `import_srt`, `caption_words`, `set_caption_font`), `project_maintain` (`font_attach`) |
| **Existing CLI commands** | `vidcraft font-attach` |
| **Existing tests** | `tests/test_ass_unicode.py`, `tests/test_audio_captions.py`, `tests/test_wave12_narration_animation.py` |
| **Documentation references** | `AGENTS.md` §12, `docs/MCP_WORKFLOW.md` |
| **Limitations** | Only 2 ASS base styles (`Punchy`, `LowerThird`); `Project` manifest has unused `brand_kit` string stub without color/logo/watermark binding; no auto-wrapping against safe zones; `presets/*.yaml` duplicated in `src/vidcraft/resources/*.yaml` |
| **Missing requirements** | Multi-preset caption styling, Vietnamese font fallback chain validation, safe-zone wrapping, persistent Brand Kit + logo/watermark overlay, YAML deduplication |
| **Recommended action** | Extend `subtitle_ass.py` + `design_tokens.py` + `BrandKit` persistence in P04 |
| **Priority** | `P1` |

### P05: VidCraft Studio Web UI

| Field | Detail |
|---|---|
| **Feature ID** | `P05-01` |
| **Name** | Local Browser Review Studio (Player, Timeline, Comments, Approval) |
| **Related phase** | `P05` |
| **Current status** | `EXISTING` (P05 Studio) |
| **Existing modules** | `src/vidcraft/preview/transport.py`, `src/vidcraft/preview/service.py`, `src/vidcraft/app/director_revision.py` (`CreativeReviewIn`), `src/vidcraft/media/proxy.py` (waveforms) |
| **Existing MCP tools** | `preview`, `director` (`attach_creative_review`), `job_get`, `job_cancel` |
| **Existing CLI commands** | `vidcraft preview-serve` |
| **Existing tests** | `tests/test_wave9_preview_frame.py` |
| **Documentation references** | `src/vidcraft/preview/transport.py` docstring |
| **Limitations** | `preview-serve` only exposes headless PNG `/frame`, `/health`, `/stats`; no HTML UI, no video/audio playback, no timeline view, no frame-pinned comments or before/after comparison UI |
| **Missing requirements** | Dark-theme responsive web UI (`vidcraft studio`), HTML5 player with seek/step/audio, read-only timeline, waveforms, asset browser, live job progress/cancel, revision diff, frame comments synced to MCP |
| **Recommended action** | Build isolated loopback Studio app in `src/vidcraft/studio/` over `PreviewTransport` in P05 |
| **Priority** | `P1` |

### P06: Text-Based Editing and Intelligent Cleanup

| Field | Detail |
|---|---|
| **Feature ID** | `P06-01` |
| **Name** | Transcript-to-Timeline Editing, Filler/Repeat Detection & Synced Cleanup |
| **Related phase** | `P06` |
| **Current status** | `DONE` (P06) |
| **Existing modules** | `src/vidcraft/app/transcript_edit.py`, `src/vidcraft/app/transactions.py`, `src/vidcraft/media/transcripts.py`, `src/vidcraft/media/stt.py`, `src/vidcraft/media/align.py`, `src/vidcraft/domain/operations.py` (`remove_silence`, `ripple_delete`, `split_at`), `src/vidcraft/render/scan.py` |
| **Existing MCP tools** | `director` (`transcript_edit`), `timeline_patch`, `project_maintain` (`transcript_attach`), Simple `video_edit` (`transcript` op), `video_caption` (`translate`) |
| **Existing CLI commands** | `vidcraft transcribe`, `vidcraft transcript-attach`, `vidcraft transcript-view`, `vidcraft transcript-edit`, `vidcraft transcript-translate`, `vidcraft search`, `vidcraft scan` |
| **Existing tests** | `tests/test_p06_transcript_editing.py`, `tests/test_silence_grade.py`, `tests/test_stt_source_range.py`, `tests/test_wave12_alignment.py` |
| **Documentation references** | `docs/TEXT_EDITING.md`, `docs/MCP_WORKFLOW.md` |
| **Limitations** | Fillers are lexical/timing signals (no acoustic model); context-dependent discourse fillers intentionally remain below auto-delete threshold for review; breath energy needs local PCM decoding |
| **Missing requirements** | None for P06 acceptance scope |
| **Recommended action** | Shipped in P06 (`src/vidcraft/app/transcript_edit.py`) |
| **Priority** | `P1` |

### P07: Podcast to Shorts and Auto Reframe

| Field | Detail |
|---|---|
| **Feature ID** | `P07-01` |
| **Name** | Podcast-to-Shorts Candidate Extraction & Smooth Auto Reframe |
| **Related phase** | `P07` |
| **Current status** | `DONE` (P07) |
| **Existing modules** | `src/vidcraft/app/podcast_shorts.py`, `src/vidcraft/media/stt_chunks.py`, `src/vidcraft/media/detect.py` (`reframe_windows` hardened), `src/vidcraft/media/motion_track.py`, `src/vidcraft/media/footage.py`, `src/vidcraft/app/maintain.py` (`retarget_project`), `src/vidcraft/storage/jobs.py` |
| **Existing MCP tools** | `director` (`podcast_shorts`), Simple `video_analyze` (`shorts`), `transcript_transcribe`, `footage_analyze`, `footage_detect`, `footage_track` |
| **Existing CLI commands** | `vidcraft shorts`, `vidcraft transcribe`, `vidcraft track`, `vidcraft retarget` |
| **Existing tests** | `tests/test_p07_podcast_shorts.py`, `tests/test_stt_chunks.py`, `tests/test_ai_detect.py`, `tests/test_footage.py` |
| **Documentation references** | `docs/PODCAST_SHORTS.md`, `docs/STATUS.md`, `docs/MCP_WORKFLOW.md` |
| **Limitations** | YOLO is optional/local-only (classical or center-weighted fallback without weights); split-screen fallback provides regions/metadata while full two-region compositor layouts remain manual |
| **Missing requirements** | None for P07 acceptance scope |
| **Recommended action** | Shipped in P07 (`src/vidcraft/app/podcast_shorts.py`) |
| **Priority** | `P1` |

### P08: Creative Automation

| Field | Detail |
|---|---|
| **Feature ID** | `P08-01` |
| **Name** | Auto B-Roll, Beat Sync, Music Ducking & Motion Graphics Presets |
| **Related phase** | `P08` |
| **Current status** | `PARTIAL` |
| **Existing modules** | `src/vidcraft/media/semantic.py`, `src/vidcraft/render/scan.py` (`beats`), `src/vidcraft/codevideo/primitives.py`, `src/vidcraft/render/motion_graphics.py`, `src/vidcraft/providers/service.py`, `src/vidcraft/domain/edit_plan.py` |
| **Existing MCP tools** | `media_scan`, `footage_search`, `codevideo`, `director`, `edit_plan`, `asset_provider`, `timeline_patch` (`set_ducking`) |
| **Existing CLI commands** | `vidcraft scan`, `vidcraft search`, `vidcraft codevideo` |
| **Existing tests** | `tests/test_beats.py`, `tests/test_wave13_creative_primitives.py`, `tests/test_wave6_creative.py`, `tests/test_production_library.py` |
| **Documentation references** | `docs/ASSET_PROVIDERS.md`, `skills/vidcraft-motion-design/SKILL.md` |
| **Limitations** | No unified beat-sync cut/transition aligner, auto B-roll timeline matcher, SFX cue suggester, or non-browser offline presets for titles/callouts/progress bars/charts/intro/outro |
| **Missing requirements** | Offline-first B-roll + beat-sync + ducking + SFX automation and editable motion graphic preset pack with non-browser fallback |
| **Recommended action** | Build `src/vidcraft/app/creative_auto.py` and offline presets in P08 |
| **Priority** | `P2` |

### P09: Creative QA and Render Performance

| Field | Detail |
|---|---|
| **Feature ID** | `P09-01` |
| **Name** | Technical/Creative QA Separation, V1/V2 Parity & Incremental Performance |
| **Related phase** | `P09` |
| **Current status** | `PARTIAL` (`INCREMENTAL` and `V2-PREVIEW` `EXISTING`; `CREATIVE_QA` `PARTIAL`) |
| **Existing modules** | `src/vidcraft/render/qa.py`, `src/vidcraft/render/preflight_strict.py`, `src/vidcraft/render/incremental.py`, `src/vidcraft/preview/evaluator.py`, `src/vidcraft/app/review_evidence.py`, `src/vidcraft/app/director_revision.py`, `src/vidcraft/render/cache_keys.py` |
| **Existing MCP tools** | `qa_inspect`, `preview`, `director` (`post_edit_qa`, `inspect_evidence`, `attach_creative_review`), `render_compile` |
| **Existing CLI commands** | `vidcraft qa` |
| **Existing tests** | `tests/test_wave13_fast_preview.py`, `tests/test_wave13_incremental_render.py`, `tests/test_wave13_review_evidence.py`, `tests/test_wave12_parity.py`, `tests/test_cache_invalidation.py` |
| **Documentation references** | `docs/engineering/WAVE13_RENDER_BENCHMARK.md`, `docs/engineering/WAVE13_AGENT_EVAL.md` |
| **Limitations** | Creative QA lacks automated deterministic detectors for caption overflow, contrast/readability, face obstruction, safe-zone violations, excessive transitions, shot pacing, and B-roll relevance; V2 still falls back to V1 for `blend != normal`, `>6` VCM, video `alpha` mattes |
| **Missing requirements** | Dedicated `creative_qa.py` detector suite, expanded golden parity & invalidation coverage, unified renderer/fallback telemetry |
| **Recommended action** | Implement deterministic Creative QA detectors and expand parity/cache tests in P09 |
| **Priority** | `P1` |

### P10: Advanced Versioning and Project Handoff

| Field | Detail |
|---|---|
| **Feature ID** | `P10-01` |
| **Name** | Independent Variants, Timeline/Visual Diff, Selective Sync & Portable Handoff |
| **Related phase** | `P10` |
| **Current status** | `EXISTING` (P10 `DONE` on Linux) |
| **Existing modules** | `src/vidcraft/storage/store.py` (additive variant/snapshot metadata), `src/vidcraft/app/variants.py` (variants, snapshots, timeline/visual diff, selective sync, conflict refusal), `src/vidcraft/app/maintain.py` (structured missing-media/relink/delivery/portable reports, package validate/import), `src/vidcraft/resources/formats.yaml` (TikTok/Shorts/Reels profiles) |
| **Existing MCP tools** | `timeline_history`, `project_maintain` (`package`, `relink`, `health`, `retarget`), `director` (`post_edit_qa`) — Full 42 / Simple 10 schemas unchanged |
| **Existing CLI commands** | `vidcraft package`, `vidcraft relink`, `vidcraft health`, `vidcraft retarget`, `vidcraft delivery`, `vidcraft missing-media`, `vidcraft validate-package`, `vidcraft import-package`, `vidcraft variants ...` |
| **Existing tests** | `tests/test_p10_versioning_handoff.py`, `tests/test_history.py`, `tests/test_wave1_packaging.py`, `tests/test_relink_hash.py`, `tests/test_wave13_soak.py` |
| **Documentation references** | `docs/MCP_WORKFLOW.md`, `docs/RELEASE_NOTES.md`, `docs/MIGRATION_GUIDE.md`, `docs/ROLLBACK_GUIDE.md` |
| **Limitations** | Platform safe-zone insets are approximate UI reservations and need live-platform preview; selective sync refuses divergent scopes rather than auto-merging |
| **Missing requirements** | None within P10 scope (verified Linux; Windows/macOS runtime remains `NOT_VERIFIED` under P11) |
| **Recommended action** | Keep additive metadata compatible; verify on native Windows/macOS when runners are available |
| **Priority** | `P2` |

### P11: Cross-Platform Hardening and Release

| Field | Detail |
|---|---|
| **Feature ID** | `P11-01` |
| **Name** | Multi-OS Validation, Stress/Failure Hardening & Human/Speech Eval |
| **Related phase** | `P11` |
| **Current status** | `PARTIAL` (Linux hardening + fresh-wheel smoke + docs verified; Windows/macOS/Human `NOT_VERIFIED`) |
| **Existing modules** | `.github/workflows/ci.yml`, `src/vidcraft/platforms/*`, `src/vidcraft/config/setup.py`, `src/vidcraft/config/diagnostics.py`, `src/vidcraft/storage/jobs.py`, `bench/soak_wave13_longform.py`, `bench/eval_wave13_speech.py` |
| **Existing MCP tools** | `settings_capabilities` |
| **Existing CLI commands** | `vidcraft doctor`, `vidcraft diagnostics`, `vidcraft setup`, `vidcraft demo` |
| **Existing tests** | `tests/test_p11_hardening.py`, `tests/test_p02_setup.py`, `tests/test_wave13_windows_security.py`, `tests/test_wave13_soak.py`, `tests/test_wave13_speech_eval.py` |
| **Documentation references** | `docs/STATUS.md`, `docs/RELEASE_NOTES.md`, `docs/MIGRATION_GUIDE.md`, `docs/ROLLBACK_GUIDE.md`, `docs/engineering/WAVE13_RELEASE_GATES.md`, `docs/engineering/WAVE13_SPEECH_EVAL.md` |
| **Limitations** | Native Windows CI on this branch/commit unrun; macOS `NOT_VERIFIED`; Windows AppContainer `NOT_IMPLEMENTED`; human usability + consented natural VI speech evaluation unexecuted; true version-upgrade and low-resource limits not run; Flagship A/B/C E2E remains blocked on P06/P08 dependencies in this worktree |
| **Missing requirements** | Native Windows CI run, macOS validation, true upgrade/low-resource checks, human usability + natural VI speech evaluation, full Flagship A/B/C E2E |
| **Recommended action** | Run native Windows/macOS CI and human evaluations in the release environment; keep unverified items marked `NOT_VERIFIED` |
| **Priority** | `P1` |

### P12: Optional Ecosystem Expansion

| Field | Detail |
|---|---|
| **Feature ID** | `P12-01` |
| **Name** | Template/Plugin SDK, Marketplace, AI Dubbing, Background Removal & Advanced 3D |
| **Related phase** | `P12` |
| **Current status** | `DEFERRED` (RFC gate framework only; no ecosystem implementation) |
| **Existing modules** | `src/vidcraft/providers/registry.py`, `src/vidcraft/ai/registry.py` (internal registries only) |
| **Existing MCP tools** | None for ecosystem/SDK |
| **Existing CLI commands** | None |
| **Existing tests** | `tests/test_p11_hardening.py::test_p12_rfc_gate_docs_exist_and_stay_deferred` |
| **Documentation references** | `docs/rfcs/README.md`, `docs/rfcs/RFC-0000-template.md`, `docs/VIDCRAFT_PLAN.md` (`Phase P12`, `Features to Defer`) |
| **Limitations** | Deferred until P00-P11 stabilize and user demand evidence is gathered; P11 remains `PARTIAL` |
| **Missing requirements** | Per-proposal approved RFCs with cost, performance budget, acceptance criteria, and rollback plan |
| **Recommended action** | Keep deferred until P11 `DONE` plus documented demand evidence |
| **Priority** | `P3` |

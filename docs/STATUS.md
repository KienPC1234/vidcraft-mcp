# Current capabilities and release status

## Phase 6.5A preview routing optimization

- Single-frame previews are silent, so audio-only features (fades, EQ, gain,
  ducking, loudness, audio beds under video crossfades) no longer force the
  full-timeline V1 reference fallback: audio tracks are stripped from the V2
  compile graph when they do not define timeline length; audio longer than the
  visual timeline explicitly keeps the V1 fallback (V1 repeats the last frame,
  V2 lowering would pad black). Deterministic
  fixtures: 23 s vertical S cold preview 29.3 s -> 0.54 s; ~5 min 1080p L
  cold preview >600 s timeout baseline -> 0.31 s (V2-slice); warm cached
  frames 6-10 ms. Evidence under `/data/phase65-evidence/preview/`; details in
  [PHASE65A_PREVIEW_OPTIMIZATION.md](engineering/PHASE65A_PREVIEW_OPTIMIZATION.md).
- Verified in base `9c787fa` (no change in this PR): V2 direct overlay windows
  are half-open, matching the frame-accurate V1 `gte(t,start)*lt(t,end)`
  window; covered by a regression test.
- Active 1080p caption burn remains ~140-180 ms per new frame (libass +
  per-frame FFmpeg/raw pipe); no persistent daemon or custom typography engine
  was added. Visual-only V1 fallbacks (dynamic motion, blend modes,
  adjustment grades, VCM transitions) remain full reference renders and are
  documented as a known limitation.

## Phase 6.5B browser render reliability & VCM maintenance

- **Confirmed root cause (reproduced through real MCP stdio):** a fresh
  1920x1080 @30 fps project with the trusted bundled 900-frame Product Orbit
  module failed with `BROWSER_RENDER_FAILED` at frame 510 after 115.6 s wall
  time (the earlier acceptance failure was around frame 398). The default
  `SandboxProfile` (`cpu_sec=120`, `wall_seconds=300`) puts
  `prlimit --cpu=120` around the managed Chromium process tree; one long
  frame loop exhausted the renderer's 120 CPU-seconds around frame 400–510
  while wall time was still below 300 s. Failure cleanup left no orphan
  browser/driver processes, no leftover temp directories and no staging cache
  directories.
- **Fix:** `scale_sandbox_for_frames()` in `render/browser_executor.py`
  scales sandbox CPU/wall budgets for multi-frame VCM loops by frame count and
  pixel area above 1080p, never shrinks an explicit profile, and clamps to the
  `SandboxProfile` hard ceiling of 3600 s:
  `area = max(1.0, width*height / (1920*1080))`;
  `cpu_sec = min(3600, max(profile.cpu_sec, ceil(frames * 0.75 * area)))`;
  `wall_seconds = min(3600, max(profile.wall_seconds, ceil(frames * 1.0 * area)))`.
  It applies to H1/H2 alpha overlay loops (`_render_alpha_overlay`) and H3
  opaque frame-fx loops (`frame_fx_sequence` with `duration_frames`).
  Isolation helper/policy, `no_net`, bwrap/prlimit/cgroup caps, user/memory/
  process/file limits and exact-hash trust are unchanged. At 1080p the computed
  budgets are: 300f 225 CPU/300 wall, 450f 338/450, 600f 450/600, 900f
  675/900 seconds (measured post-fix wall consumption was ~0.27–0.28 s/frame;
  inferring the pre-fix 120 s CPU limit from the failure frame 510 gives
  ~0.24 CPU s/frame, and historical frame ~398 gives ~0.30). Explicit
  caller-supplied CPU/wall values act as floors, not caps; scaled values are
  clamped to the SandboxProfile 3600 s ceiling.
- **Acceptance verification (real MCP stdio, fresh workspace per run,
  1920x1080 @30 fps, trusted `product-orbit` module):** 300f succeeded in
  84.2 s (300 frames/10 s), 450f in 121.0 s (450/15 s), 600f in 170.4 s
  (600/20 s). 900f succeeded **3/3 attempts**: 241.5 s, 249.3 s and 250.4 s
  (900 frames/30 s each; identical MP4 SHA-256 across attempts). ffprobe
  confirmed exact frame counts and duration; frame analysis found no black
  or identical frozen frames (900f min changed-pixel fraction 0.00073, min
  luma 32.23, max 32.84) and frames around historical failures 398/510 plus
  first/last frames were inspected in the contact sheets. After the 900f
  runs no orphan browser/driver processes, temp dirs or staging dirs remained.
  Evidence is under `/data/phase65-evidence/{browser,product-orbit,rendered-videos,contact-sheets}/`.
- **Regression tests:** deterministic tests cover the budget formula/bounds/
  explicit-profile floor behavior, alpha path wiring, direct
  `frame_fx_sequence(duration_frames=...)` scaling, executor close on
  failure/success, and staging cleanup after a mid-loop failure (no long
  render in the test suite).
- **VCM maintenance assessment:** [VCM maintenance assessment](VCM_MAINTENANCE.md)
  and [deprecation readiness assessment](engineering/VCM_DEPRECATION_ASSESSMENT.md)
  — measured ~10.7k VCM-specific production LOC and ~8.2k dedicated test LOC;
  the historical Phase 6.5B **FEATURE_FREEZE** recommendation remains recorded,
  current policy classification is **DEPRECATION_CANDIDATE** (feature-frozen,
  no VCM removal or runtime warning in Phase 6.5).
- **Known preview-pool note:** pooled `_PooledBrowserSession` preview sessions
  still use the default 120 CPU-s/300 s sandbox lifetime per pooled browser
  (pre-existing; long continuous preview sessions recycle only on idle TTL or
  process exit).
- **Limitations:** the 900-frame acceptance exercised the H1/H2 alpha path
  with the Product Orbit module; H3 frame-fx long-clip budget scaling is
  covered by deterministic unit tests, not a 900-frame real export. Timings
  are from one Linux host without GPU acceleration; the acceptance project
  used a backdrop plus the VCM overlay, not the full Project C title/audio mix.

## Phase 6.5C editorial captions, diagnostics and audio crossfade

- **In-place caption edits (`set_text`)**: new typed `timeline_patch` op
  (`clip_id`, `text` ≤ 6000 chars) updates a text clip without remove/re-add.
  Preserves clip ID, track, timing, style/lang, transform, effects, motion and
  template metadata; Unicode/Vietnamese/newlines pass verbatim; empty or
  whitespace-only text clears the visible caption (dropping karaoke words for
  karaoke clips). `caption_words` updates the clip `text` to the visible
  joined word tokens so SRT and burned ASS agree; non-empty karaoke text
  changes via `set_text` still refuse with `SCHEMA` pointing at
  `caption_words`. Uses the
  existing atomic batch/base_revision/request_id/dry_run/idempotency/preview
  cache invalidation flow. `op_catalog` now lists 54 ops.
- **Caption overlap diagnostics**: `creative_qa.detect_caption_timing` runs an
  O(n log n) sweep for same-track caption overlaps, duplicate simultaneous
  identical captions (same lang/style only; different-language tracks and
  independent title layers are intentional) and captions outside enabled
  visual content bounds. Findings are advisory (`caption_timing`) with clip
  IDs, track IDs, frame intervals, reason and suggested correction; preflight
  emits `CAPTION_OVERLAP` / `CAPTION_DUPLICATE` / `CAPTION_BOUNDARY` warnings,
  never blocks or auto-edits.
- **Opt-in audio crossfade**: `set_transition` accepts optional
  `params={"audio_crossfade": true}` persisted on `Transition.params`. On the
  v1 render path, affected source audio (embedded audio of the two V1 clips
  when manifest-proven, and explicit audio clips whose windows match the two
  sides) gets complementary `afade` curves across the folded video overlap;
  unrelated narration is untouched and explicit user fades combine by max (no
  double apply). Source offsets, 44.1/48 kHz, mono/stereo, multiple transitions
  and fractional fps are covered by sine-tone RMS/amplitude tests. Default
  `params={}` remains unchanged (V1 embedded audio still ignored, existing
  `TRANSITION_XFADE` warning); opt-in emits `TRANSITION_AUDIO_XFADE`. The
  silent v2 single-frame preview strips audio-only transition parameters and
  serves `v2-slice` (video pixels are unaffected); v2 export lowering refuses
  parameterized transitions (v1 fallback, no silent drop).
- **Overlay timing regression**: Phase 6 finalization's frame-accurate half-open
  overlay window (`gte/lt`) was already covered by
  `tests/test_phase6b_editorial.py::test_overlay_enable_window_is_frame_accurate`;
  two stale graph-string assertions in `tests/test_wave2_backend.py` were
  updated to the half-open expression.
- **Verification/evidence**: `tests/test_phase65c_editorial.py` (34 tests) plus
  focused op-catalog/editorial/audio/QA/parity/incremental suites pass; ruff and
  mypy pass. Real in-process MCP measurements (7 repeats, timeline_get summary
  + one timeline_patch commit): ten-caption update 4,534 → 3,141 bytes
  (-30.7%, 20 → 10 ops); single caption edit 2,542 → 2,396 bytes (-5.7%,
  2 → 1 ops); wall-time medians are machine-local and not claimed as speedups.
  Evidence: `/data/phase65-evidence/mcp-workflows/phase65c_caption_edits.json`,
  `/data/phase65-evidence/editorial/caption_editing_and_diagnostics.json`,
  `/data/phase65-evidence/editorial/audio_crossfade_measurements.json`.
- **Limitations**: audio crossfade applies to the v1 render path only and is
  linear (`afade` tri) over the applied overlap; v2 export keeps a typed block
  until it models audio-under-transition (silent single-frame preview strips
  the audio-only params); audio-only export does not fold video transitions
  and keeps the authored duration, though opt-in `audio_crossfade` applies the
  fade/shift and leaves trailing silence equal to the overlap; cross-track
  caption overlaps of different text are treated as intentional layers and
  are not flagged. No new MCP tools, dependencies, renderers or caption
  formats were added.

## Phase 6B editorial workflows & production validation

- **Real MCP workflow validation:** creative acceptance projects were executed
  end-to-end through the real MCP stdio server (no direct project-file edits):
  vertical short with Vietnamese captions/narration/animated title and three
  revisions; 5-minute 1080p long-form video with 24 cuts, lower thirds,
  overlays, narration/music beds and iterative revisions; technical product
  showcase with the external Sculta CLI (GLB/PNG handoff, linked source,
  Product Orbit scene, source revision, dry-run/commit replacement, revert and
  reopen); and a generic narration file-handoff workflow (espeak-ng WAV,
  longer/shorter replacement handling). Evidence lives outside Git under the
  Phase 6 evidence folder; synthetic footage and espeak-ng speech are labeled
  as such.
- **Acceptance results:** A (1080x1920, 43 s, 1290 frames) 4 exports across 3
  revisions, animated title verified (dark card width grows ~852→1006 px over
  frames 1→20). B (1920x1080, 30 fps, 24 cuts, 22 captions,
  lower thirds, overlays, narration+music): v1 299.0 s / 8970 frames, v2 and
  v3 final 299.2 s / 8976 frames after the 15→9 transition edit; B used the
  explicit delivery override `preset=veryfast, crf=20` (A/C/D used defaults).
  C (1920x1080, 30 s, 900 frames): Sculta source edit → SOURCE_CHANGED →
  dry-run triangle_count diff → GLB/PNG replace → relink → revert → reopen,
  3 exports. D (1920x1080, 20 s, 600 frames): longer narration replacement
  keeps clips/captions, shorter is rejected with `ASSET_TOO_SHORT` and zero
  mutation. All final exports A–D have `qa_inspect` `post_export.ok=true` with
  no issues.
- **Confirmed editorial fixes:**
  - Keyframed overlay `scale` motion (`motion_add property=scale`) failed the
    v1 FFmpeg graph with “Expressions with frame variables ... not valid in
    init eval_mode”; still-image overlays also stayed frozen on the first
    frame because the PNG input was a single frame. The overlay scale filter
    now uses `eval=frame` when scale keyframes exist and animated stills are
    looped/fps-normalized into a frame stream; covered by a preview regression
    test that asserts the overlay actually grows across frames.
  - `preview` default `timeout_ms` raised from 30 s to 120 s in `PreviewIn`,
    `preview_action_core` and `PreviewContext` because a cold v1 reference
    preview on a realistic 43 s 1080x1920 timeline needs ~24–64 s; timeout
    errors now suggest retrying or raising `timeout_ms` (max 600000). Simple
    Mode `video_preview(kind="frame")` now also accepts `timeout_ms`. A
    5-minute v1-fallback preview (~197 s cold) needs an explicit larger budget.
  - `timeline_get(summary=true)` includes a bounded `text` preview (120 chars,
    `text_truncated` flag), `style_id` and `lang` for text clips, so caption
    audits and revisions usually avoid a per-clip `timeline_get(clip_id=...)`
    call; `clip_id` still returns the complete clip.
  - Docs/skills now recommend `job_get(wait_ms=30000)` (blocks up to 30 s,
    returns early on completion, repeat until terminal) instead of a tight
    poll loop: naive polling baseline 26 calls / 23,800 bytes → 16 calls /
    18,807 bytes with the same harness and `wait_ms`. The summary text preview
    lets the caption revision workflow skip the per-clip fetch → 15 calls /
    18,040 bytes. Versus the naive baseline that is -42% calls / -24% payload;
    incremental vs the wait-only baseline is -1 call / -767 bytes (the summary
    response grows 1,747→1,963 bytes, offset by dropping an 877-byte per-clip
    read) at the same ~40 s wall time.
- **Visual/audio QA:** contact sheets and representative preview frames were
  inspected for Vietnamese diacritics, wrapping, safe margins, overlays and
  alpha. `qa_inspect` post-export detected audio clipping on the initial 0 dB
  narration take; acceptance scripts use -4 dB narration gain and the detector
  is demonstrated in `audio-qa/audio_clipping_detection.json`.
- **Documentation cleanup:** Phase 5 headings now reflect merged PR #16/#17;
  MCP workflow/skill guidance updated for blocking job waits and compact text
  summaries.
- **Limitations:** VoxCPM2, Blender and ComfyUI are not installed on this host
  (`NOT_INSTALLED`); the narration workflow is the generic espeak-ng file
  handoff, not VoxCPM2 output. The 900-frame Product Orbit scene export that
  hit `BROWSER_RENDER_FAILED` at frame 398 in this environment was fixed in
  Phase 6.5B (see above; VCM remains feature-frozen). The Phase 6 acceptance
  project used a 300-frame Product Orbit scene followed by the Sculta PNG
  artifact and exports successfully. Cold v1
  reference previews on long/complex timelines remain slow (43 s vertical
  ~64 s; 5-minute ~197 s; explicit `timeout_ms` up to 600000 documented). No
  new MCP tools, dependencies, renderers or external adapters were added.

## Phase 5B external tool workflows (merged in PR #17)

- **Tool strategy:** external creative tools remain optional and external;
  this phase adds no new tool integrations, runtime dependencies, installer
  steps or MCP-server discovery. Existing optional integrations (FFmpeg,
  browser runtime, Remotion adapter, whisper.cpp STT) are unchanged.
  Integration catalog and honest verification states live in
  [Interoperability](INTEROPERABILITY.md) and the
  [external-tool skill reference](../skills/vidcraft-project-workflow/references/external-tools.md).
- **Sculta POC:** official v0.5.1 prebuilt Linux binary run in an isolated
  `/tmp` directory (SHA-256 verified). Verified CLI `eval` (including
  `--render`/`--out`) and `inspect`; the official Sculta MCP server was verified
  separately with a direct local stdio JSON-RPC smoke (`initialize`,
  `tools/list` = eval/inspect/tx/export, `eval`→GLB, `export`→PNG with inline
  image), not through a commercial MCP host. Sculta CLI has no `export`
  subcommand (`export` is an MCP tool). Demo A itself uses the CLI. GLB/PNG
  handoff, linked `.sculta` source, Product Orbit timeline export, source
  revision, replacement and reopen are demonstrated with original models (demo
  evidence in the Phase 5B PR/report).
- **Generic external workflows:** transparent PNG-sequence overlay export,
  narration WAV replacement/duration conflict/revert, external image revision,
  and missing-tool/source recovery export + relink verified offline via the
  Phase 5A handoff with generic fixtures (`VERIFIED_FILE_HANDOFF`,
  `VERIFIED_GENERIC_FIXTURE`). Blender, VoxCPM2, ComfyUI, Manim, Inkscape,
  Playwright MCP and Figma MCP are documented/skill workflows only
  (`NOT_INSTALLED` or `NOT_CONFIGURED`; no fabricated execution). Whisper.cpp's
  existing optional STT integration is unchanged; its external binary was not
  installed on this host (`NOT_INSTALLED`). External Remotion project handoff
  is file-only; the existing optional adapter is untouched.
- **OpenTimelineIO:** isolated `0.18.1` POC round-tripped rational timing,
  tracks, clip and a text marker; effects/transforms/mattes/VCM are
  metadata-only, text maps to markers and media references need relinking.
  Recommendation: keep `timeline.json` canonical; no production OTIO subsystem
  in this phase.
- **Skill/docs:** updated `vidcraft-project-workflow` (+
  `references/external-tools.md`) and primary `vidcraft` skill; focused guide in
  [Interoperability](INTEROPERABILITY.md). No new skill packages, tools,
  dependencies or plugin/catalog runtime.

## Phase 5A external media handoff (merged in PR #16)

- **Shared handoff:** existing `asset_ingest`/`asset_inspect` and project
  asset manifest remain authoritative. Added media compatibility reports
  (container/codec, alpha, color range/space/transfer, rational FPS, VFR signal,
  frame count, audio layout, project aspect/timebase checks) and structured
  image-sequence ingestion (numbered PNG/JPEG/WebP frames, explicit `fps` and
  `start_frame`, deterministic ordering, missing/duplicate/dimension validation,
  alpha-preserving lossless QTRLE `.mov` copy, cancellation cleanup; EXR
  deferred). See [Interoperability](INTEROPERABILITY.md).
- **Linked external sources:** additive `external_source` metadata on existing
  asset records (`source_kind`, `application`, project-relative/absolute
  `source_reference`, optional sha256 fingerprint, `source_revision`,
  `artifact_role`). `project_maintain` actions `link_source` and `source_status`
  report `CURRENT`/`SOURCE_CHANGED`/`SOURCE_MISSING`/`ARTIFACT_CHANGED`/
  `ARTIFACT_MISSING`/`RELINK_REQUIRED`/`UNLINKED`; sources are data only and
  never executed. Missing source/app keeps rendered artifacts playable.
- **Safe artifact replacement:** `replace_asset` validates candidate media,
  compares technical differences and every clip/matte/VCM usage, supports
  dry-run and `base_revision`, rejects too-short/unverified/FPS-mismatched/
  kind-mismatched replacements, requires review opt-in for aspect/alpha/audio/
  color/VFR changes, preserves timeline placement and edit stacks, stores
  copy-mode versions under `source/revisions/`, bumps project revision and
  pins a new asset snapshot, invalidates content-addressed caches and derived
  thumbs/waves, and supports `revert_asset` as a new asset revision validated
  against the current timeline usages with the same conflict/review rules
  (dry-run, `base_revision`, `allow_review_required`). Identical bytes repair
  a missing/corrupt current artifact as a new revision; derivative failures
  remove stale thumbs/waves and are reported instead of claimed; failed
  revision commits roll back manifest and revision-pinned snapshots. Original
  bytes are never overwritten.
- **Portability/security:** non-excluded project-relative source files are
  included in the project archive; when a fingerprint was recorded
  (`fingerprint=true`, the default) sha256 is verified; `package` optionally
  includes single referenced external source files (`include_sources=true`,
  128 MiB cap). Sensitive/dependency paths (`.env*`, credentials/keys, model
  weights, `node_modules`, virtualenvs, VCS/cache dirs, symlinks) are excluded
  from the project walk and external inclusion; handoff `external_sources` are
  validated for archive presence and sha256 (when a fingerprint was recorded).
  Missing sources are portability warnings; a changed linked source fails
  packaging and `validate_package` hash validation instead of shipping stale
  bytes (project portability validation reports it as a warning; the project
  itself remains valid and playable). Archive validation accepts directory
  entries, rejects unsafe/Windows-reserved member names, caps archives at
  20,000 entries / 2 GiB uncompressed and rejects symlinked variant/snapshot
  targets.
  Existing 42 Full / 10 Simple MCP tools are unchanged; all new behavior uses
  existing tools/actions and no new dependencies.
- **Verification:** focused offline suites `tests/test_phase5a_interop.py`,
  `tests/test_phase5a_sequences.py` and `tests/test_phase5a_hardening.py`
  (62 tests); see Phase 5 PR checks for full CI and external-tool
  demonstrations. No new mandatory dependency, second asset
  database, plugin framework or execution capability.

## Phase 4A engineering efficiency & CI (`perf/phase4a-ci-test-optimization`)

- **Duration-aware sharding:** `.github/scripts/test_shard.py` uses deterministic
  LPT bin-packing from `.github/test-timings.json` (Linux timings populated from
  a full local JUnit run; Windows falls back to Linux/default until refreshed),
  with safe fallbacks for missing/malformed timings, new/deleted/renamed modules,
  empty shards and `--dry-run`. `tests/core` is excluded from shard assignment;
  integration shard 0 runs a short Python 3.11 `tests/core` parity step. Local
  predicted shard loads: **312.0 / 312.0 / 311.9 / 311.9 s** versus old
  alphabetical **260.0 / 296.6 / 265.8 / 425.4 s** (max-vs-mean imbalance
  **36.4% → <0.1%**, max/min ratio **1.64 → 1.00**; `test_gui_state.py` uses
  the 3.0 s default fallback).
- **CI optimization:** branch pushes no longer duplicate PR runs (`push` only
  `master`); PR concurrency cancels stale runs while master/manual runs get
  unique groups; a conservative fail-open `change_scope.py` classifier skips
  heavy jobs for docs/skills-only changes while running lightweight
  documentation/skill/release/RFC checks and always reporting `ci-ok`; Playwright
  and npm caches, FFmpeg presence check, and job/step timeouts added. Manual
  Windows dispatch remains.
- **Test runtime/reliability:** removed a duplicate flagship demo encode in the
  direct smoke test (full CLI flagship E2E retained); memoized repeated host
  probes in the P03 setup integration test; bounded long-poll + cancel cleanup
  in narration/review-evidence export waits; clearer strict-preflight assertion
  in creator baseline; removed dead `_tiny_wav` helper; closed the persistent
  preview browser pool at test-module teardown so balanced browser-heavy shards
  cannot leak Chromium descendants into containment security tests; bounded
  kernel teardown grace in those zero-orphan assertions. No tests skipped or
  assertions weakened.
- **Verification:** local monolithic run recorded 1927 passed/13 skipped with 7
  failures caused by an attempted session-scoped font fixture breaking per-test
  `allowed_roots`; fixture reverted to function scope and all 7 tests rerun
  green (effective **1934 passed, 13 skipped, 0 failed**). Sharding/CI routing
  unit suites: `tests/test_shard_tooling.py` (38) and
  `tests/core/test_ci_routing.py` (16).
- **Measured branch CI (head `ea882cf`):** pull_request run `52236683122`
  success in **347 s** wall / **1,162** aggregate runner-seconds; shard pytest
  times **143.3 / 233.3 / 263.8 / 267.3 s** (max-vs-mean **17.7%**, slowest job
  316 s) versus PR #13 baseline 409 s wall / 1,214 s aggregate / 350 s slowest
  pytest (**54.9%** imbalance); per-PR-commit runner use drops ~51% because
  branch pushes no longer duplicate PR runs. Manual `workflow_dispatch`
  `52238001365` succeeded **12/12 jobs** (Linux + Windows): 509 s wall / 2,750
  aggregate runner-seconds (baseline manual 639 s / 3,209 s), Windows pytest
  218 / 255 / 338 / 401 s. Change-aware docs/skills-only routing is covered by
  the classifier/workflow unit tests (including a real git rename/diff test);
  a docs commit inside a code PR still conservatively runs full CI because the
  PR diff contains code.

## Phase 4B asset discovery (`feat/phase4b-intelligent-asset-finder`)

- **Provider capabilities:** existing registry extended additively with
  category/capability metadata (`search`, `resolve`, `preview`, `acquire`,
  `reference_only`, `local_search`, `pagination`, `offline`,
  `requires_project`); existing provider contracts and defaults are preserved.
- **YouTube reference discovery:** optional keyed official Data API v3
  provider (`search` + bounded `videos.list` enrichment). Results are
  reference-only (`reference_only=true`, no download options/thumbnails,
  `license_status="UNKNOWN"`), never cached/ranked with eligible media, and
  acquisition returns typed `REFERENCE_ONLY`. No scraping, yt-dlp or downloads.
- **NASA Image and Video Library:** keyless official API provider with
  conservative rights (`REVIEW_REQUIRED` by default, third-party notices stay
  review-required, explicit PD/CC0 can be `ALLOWED`), required attribution,
  exact `images-assets.nasa.gov` download allowlist and variant `resolve`.
- **Local footage finder (`local_library`):** searches authorized project
  assets (optional explicit workspace scope) by filename/title/description/
  tags/transcript/metadata without AI models, with Unicode/Vietnamese
  diacritic folding and rational frame timestamps. Optional `filters.semantic`
  reuses existing local CLIP/MiniLM indexes and degrades with typed diagnostics
  when models/extras are absent. Existing manifests + bounded in-process cache
  are the index; stale/missing files are reported.
- **Multi-provider discovery:** bounded concurrent `providers=[...]` search
  (max 8, default timeout 20 s, partial failures in `diagnostics`), reference-only
  separation, deterministic explainable ranking with reasons/warnings and a
  diversity adjustment, cross-provider deduplication by source URL/verified
  hash, and explicit filter reporting (`filter_report`, `unsupported_filters`).
- **MCP/agent surface:** `asset_provider` adds `capabilities`, `inspect` and
  `attribution` actions plus `providers`/`filters`/`query_variants`/`intent`
  fields without new tools (Full 42, Simple 10); Simple local search uses
  `video_analyze(action="search", search_mode="local")`. New
  `vidcraft-asset-finder` skill and updated provider guide.
- **Verification:** mocked provider suites are offline; opt-in live smoke tests
  are separate (`VIDCRAFT_LIVE_ASSET_TESTS=1`). Live NASA metadata search+resolve
  was verified manually (YouTube live remains `NOT_CONFIGURED` without a key).
  A real search→inspect→approve→acquire→manifest→timeline→preview→QA→export→
  reopen E2E runs with mocked NASA API/download fixtures. Synthetic local
  metadata benchmark (`verify_files=false`): 100 records cold 5.3 ms / warm
  1.6 ms; 1,000: 40.8 / 11.0 ms; 10,000: 417 / 115 ms; mocked three-provider
  bounded search ~54 ms vs 150 ms sequential. See
  [Asset providers](ASSET_PROVIDERS.md).


## Phase 3 architecture simplification (`refactor/phase3-architecture-simplification`)

PR #12 merged into `master` at `92b0b99`; Phase 3 continues from that baseline.
Linux x86_64 verified locally (full 4-shard suite **1882 passed, 12 skipped,
0 failed**, including the opt-in real Remotion timeline E2E), with the policy
below recorded in [architecture/README.md](architecture/README.md).

- **Dead code removal:** deleted five production-dead modules
  (`render/scene_runtime.py`, `codevideo/{composition,components,scene_staging}.py`,
  `render/frame_ports.py`; 1,041 production lines and their obsolete tests),
  after moving `_safe_background` into `render/motion_graphics.py` with
  regression coverage for unsafe/transparent backgrounds.
- **Renderer modularization:** `render/codevideo_render.py` (3,345 lines) is
  now a 1,167-line facade/orchestrator plus `codevideo_contract.py` (698,
  pure role/entrypoint/neighbor contracts), `codevideo_prepare.py` (712,
  isolation/cache/package extraction/preflights) and `codevideo_fx.py` (831,
  H3 frame-input pipeline). Public names and cache keys are unchanged; shared
  module lookup and hash helpers moved to `codevideo/build.py` and
  `codevideo/trust.py`, removing Remotion's import of the browser renderer.
- **Integrity fixes:** Remotion restored source is validated against the
  verified package's `bundle.lock.json` tree hash before reuse and persistent
  worker sessions are keyed by source identity; corrupt TrustStore writes fail
  closed with `TRUST_STORE_CORRUPT` without modifying the file; POSIX chunk
  leases retry bounded contention and raise `CONFLICT` instead of running
  unleased. QA rejects clip `backend`/module runtime mismatches.
- **MCP simplification:** Simple and Full export share one single-snapshot
  `plan_export` (Simple export static preflight/review-token/render-inputs
  snapshot **3→1**, post-export verification separate); tool names, schemas,
  review-token and preflight semantics unchanged.
- **Verification:** real Remotion timeline flow (build → trust → timeline →
  preflight → export → reopen → prop edit → re-export, pixel/ffprobe checks)
  passes opt-in via `VIDCRAFT_REMOTION_E2E=1` (~23 s); GitHub Actions on
  `d95699d` are green for push `52225010813`, PR `52225031731` and manual
  Windows integration `52225038846` (Linux/Windows core + integration shards
  0–3). All matched 640×360 performance
  checks stayed within run noise (<5%), except Remotion warm cache-hit still
  **11.7→14.7 ms** (+3 ms absolute) for the package/source verification step.
- **Policy:** FFmpeg stays the delivery default; browser-html VCM is
  feature-frozen; Remotion remains optional/experimental and frozen; shared
  `.vcm` infrastructure stays engine-agnostic (see
  [architecture/README.md](architecture/README.md#creative-engine-policy-phase-3)).


## Phase 2 stabilization — nextgen branch (`refactor/nextgen-architecture-remotion`)

Independent review of the Phase 1 commits (`0245829..69cfdee`) and targeted
Phase 2 work (Linux x86_64 verification; details and evidence in
[REMOTION_EVALUATION.md](engineering/REMOTION_EVALUATION.md)):

- **Security / correctness fixes:** Remotion `required` sandbox mode no longer
  retries direct when `bwrap` exists but namespace creation fails (fails closed
  with `SANDBOX_UNAVAILABLE`); explicit trusted `.vcm` package paths now work
  for MCP Remotion preview; still/movie caches verify SHA-256 (same-size
  corruption is a miss) and malformed metadata cannot crash; Player preview
  inlines allowed image/font assets and CSS imports; wheel runtime discovery
  and install hints are accurate (`VIDCRAFT_REMOTION_RUNTIME` needed for
  installed wheels). The CI-only `test_p05_playwright_browser_ui_optional`
  failure was a real CSS/`hidden` race (`#frame-image { display: block }`
  overrode `[hidden]`), fixed in Studio CSS and the test now waits for rows.
- **Timeline transactions:** `timeline_patch` and app `commit_ops` now share
  one atomic engine (`app/transactions.py`), closing trust/VCM, sequence
  closure, SRT import, model-slot and asset-manifest gaps in `commit_ops`
  while preserving both public contracts and idempotency/rollback semantics.
- **Cache reliability:** preview cache sidecars validate through
  `FrameCacheEntry` (malformed files ignored), publication/quarantine is
  serialized with a cross-process lock, memory caching is byte-bounded,
  returned entries are copies, incremental chunk quota/purge respects shared
  in-use leases, Remotion bundle publication is locked and keyed by source +
  runtime hash (concurrent workers tested), and asset preview signatures
  include live file identity so unmanifested byte replacement invalidates.
- **Preview correctness:** V1 reference previews skip audio mixing/encoding
  (`include_audio=False`, picture identical) and the historical
  `3863.92 → 4351.22 ms` cold difference was reproduced as run-to-run
  variance (median 4089 vs 4274 ms across 7 alternating runs), not a code
  regression.
- **Output quality:** Remotion `renderMedia` now writes `yuv420p / tv /
  bt709` (PNG capture + BT.709), and HD SDR final + incremental chunk/assembly
  paths stamp BT.709 VUI tags (with explicit BT.709 matrix conversion) verified
  by the golden gradient/bars fixture
  (`tests/fixtures/golden/gradient_bars_320x180.png`). Safe margins have one
  authoritative source (`resources/formats.yaml`) shared by
  `design_tokens`, `creative_qa` and aspect presets (`square_social` bottom
  fixed to 120 px, sides 60 px). Export delivery QA receives the backend's
  applied HD SDR color tags and fails on missing required tags.
- **Remotion performance:** one browser per request, lazy bundler/esbuild
  imports, persistent fontconfig cache inside `bwrap`, and a bounded
  persistent per-project still worker (`worker.mjs --serve`, capped 2
  sessions, 60 s idle reap, process-tree cancellation). Repeated warm stills
  now take **0.58–0.62 s** on the 640×360 smoke composition and **1.17–1.40 s**
  at 1080p in the showcase (previously 2.9–3.7 s one-shot), with a ~13–16 s
  cold bundle rebuild after runtime changes. The Phase 2 showcase rerun took
  **224.66 s** (Phase 1: 258.95 s); hybrid prop-edit export 8.6 s (was 10.1 s).
  All standalone/timeline showcase videos probe as `yuv420p / tv / bt709`.
  Native Windows/macOS Remotion remain `NOT_TESTED`. Phase 2.5 (`87e2e87`,
  `b8dd908`) verified fonts natively without `fc-list`, fixed the FFmpeg 9.1
  native-AAC `nmr` coder hang with `-aac_coder twoloop` (plus process-tree
  cleanup and test cancellation), and made the manual Windows integration
  workflow green on shards 0–3 (`docs/engineering/REMOTION_EVALUATION.md`
  §8.11); QA now routes Remotion clips to the Remotion probe instead of
  requiring VCM Chromium.
- **GPU / hardware acceleration (measured, not enabled by default):** on the
  RTX 4070 SUPER host, NVENC encode is 2.07× faster than libx264 in isolation
  and `hwaccel=auto` makes VidCraft's 135 f export ~14% faster (only the final
  encode switches encoder); NVENC `cq` is now calibrated to `crf+5` to avoid
  ~64% file inflation. Remotion `gl=angle-egl` (direct host) halves 1080p
  Product Launch (42.1 s→20.5 s) but requires GPU device passthrough inside
  `bwrap`; that was deliberately **not** enabled because it exposes the GPU
  driver/VRAM to untrusted compositions. NVDEC and Remotion `hardwareAcceleration`
  had no material VidCraft end-to-end benefit. Details in
  [REMOTION_EVALUATION.md §8.6](engineering/REMOTION_EVALUATION.md).

## Architecture reset — nextgen branch (`refactor/nextgen-architecture-remotion`)

Baseline: `master` at `6784b45`. Linux (`x86_64`) verification on this branch:

- **Architecture / cleanup:** removed the duplicate `presets/*.yaml` mirror
  (`src/vidcraft/resources/` is the single packaged copy), removed tracked test
  bytecode and unused Python dependencies, restored one canonical MCP envelope
  shape for Director actions, and removed dead render/resource helpers.
- **Preview and rendering performance (verified):** in-process preview cache
  hits skip sidecar/SHA/decode work (`warm seek 2.43 ms → 0.55 ms` on the
  Wave 9 640×360 fixture), ffprobe results are cached by binary/path/stat
  (`67.94 ms → 0.026 ms` warm), and V1 reference frame extraction uses exact
  input seeking (`1.79×` at frame 350 of a 12 s 1080p clip, byte-identical
  pixels). VCM package inspection is cached by file identity while trust is
  rechecked on every frame. Incremental rendering still reuses content-keyed
  chunks (`17/18` on a title edit, `4.61×` vs clean render in the local run).
- **Optional Remotion adapter (`EXPERIMENTAL`, Linux verified):**
  [Remotion guide](REMOTION_OPTIONAL.md). Remotion `4.0.551` compositions are
  packaged as deterministic `.vcm` extensions with retained editable TSX,
  exact-hash trust approval, content-addressed bundle/still/movie caches,
  isolated Node worker (Linux `bwrap` verified with loopback enabled), a
  self-contained Remotion Player HTML prototype, and timeline attachment via
  `add_vcm_clip(backend="remotion")` over real FFmpeg footage. Real 30 fps
  renders and Vietnamese diacritics were visually inspected. Windows/macOS,
  `ISOLATION_REQUIRED` fail-closed paths outside Linux, browser-side
  `@remotion/web-renderer`, and full editor UX remain **`NOT_TESTED`**.
  Remotion is source-available (not OSI); operators must check license
  eligibility. Heavy CSS compositions render slower than real time in the
  measured Linux software-rendering runs (3.55–4.14 fps at 1080p; Player edits
  remain instant).
- **P10 `DONE` (Linux):** independent project variants, named snapshots,
  deterministic timeline diff, visual A/B frame diff, captions-only selective
  sync preserving audio tracks, conflict refusal (no auto-merge), TikTok /
  YouTube Shorts / Instagram Reels delivery/safe-zone profiles, structured
  missing-media/relink/delivery/portable-validation reports, and offline
  package validate/import with legacy Wave 1-13 project compatibility
  (`tests/test_p10_versioning_handoff.py`).
- **P11 `PARTIAL`:** offline hardening checks for Unicode/space workspaces,
  legacy migration, missing-media/dependency failure injection, background job
  cancellation and interrupted-job recovery, CLI setup/doctor/demo smoke,
  fresh offline wheel build/install/uninstall smoke, and doc-link audit
  (`tests/test_p11_hardening.py`). Release, migration, and rollback guides are
  published in [RELEASE_NOTES.md](RELEASE_NOTES.md),
  [MIGRATION_GUIDE.md](MIGRATION_GUIDE.md), and
  [ROLLBACK_GUIDE.md](ROLLBACK_GUIDE.md).
- **P12 `DEFERRED`:** no marketplace/plugin/template SDK was built; the RFC
  gate and `DEFERRED` template live in [docs/rfcs/README.md](rfcs/README.md).

**`NOT_VERIFIED` on this branch:** native Windows CI, macOS, human usability
evaluation, consented natural Vietnamese speech evaluation, and full Flagship
Workflows A/B/C independent creative review. MCP Full Mode remains `42` tools
and Simple Mode remains `10` tools under its schema/size gate. P04–P08 code
now present on `master` includes templates, Studio, transcript editing,
podcast shorts and creative automation; the earlier note that they were absent
from the worktree is historical.

## Wave 13 baseline status

The Wave 13 Linux integration candidate on `feat/wave13-production` (`ff0d38d` /
`3f01462` code, branched from verified `master` `a4fd26c`) passed `1,736` tests
with `10` skipped (`0` failures) across four Linux shards plus `35 passed` in the
real VieNeu CPU + Faster Whisper opt-in suite on 2026-12-09. The prior Wave 11
baseline at `39c7d5f` (`c099729` CI) passed Linux and Windows CI integration.
Wave 13 awaits native Windows CI verification and human listening evaluation
(`CANDIDATE_WITH_LIMITATIONS`).
[CI baseline](https://github.com/KienPC1234/vidcraft-mcp/actions/runs/48026205712)

Native Windows browser and delivery checks run in the manual integration
workflow. [Regression commands](../CONTRIBUTING.md#checklist-before-pr)

| Workflow | Verified behavior | Boundary |
|---|---|---|
| Core edit | Atomic typed patches and history, rational frame timing, immutable media ingest, nested sequences and manual multicam | Inspect the current revision and use dry-run before commit |
| Workspace handoff | Portable project discovery, revision-aware retarget and revert, ZIP handoff for transitive mounts with per-project checksums, plus P10 variants/snapshots, structured missing-media/delivery/portable reports, offline `validate-package`/`import-package`, and selective captions-only sync with explicit `CONFLICT` refusal | Captions-only sync preserves audio tracks; conflicts are never auto-merged. Relink external media in the receiving workspace; platform safe-zone insets are approximate and need live-platform preview |
| Production delivery | V1 FFmpeg renders preview, final video (with safe content-addressed incremental chunk reuse on single/multi-shot edits), plus audio-only output and SRT. Commercial rights checks run before queueing. QA can pin timeline and manifest inputs with a review token | Unsupported rate-control/HDR/resampling profiles and stubbed runners fall back cleanly to full V1 graph execution |
| Interactive preview | MCP PNG screenshots and frame diagnostics via `v2-slice` / `v2-vcm-overlay` with pooled Chromium reuse, image/luma-video track mattes, static and karaoke ASS captions, and up to 6 simultaneous VCM layers; unsupported stacks route explicitly to `v1-preview` | Non-normal blends, `transitions + VCM`, RGBA non-VCM video overlays, video `alpha`/`alpha_inv` mattes, dynamic `motion`, VFR+VCM, adjustment layers, and `>6` VCM layers remain on `v1-preview` |
| RenderIR v2 slice | Opt-in cuts, crossfades, constant speed, exact VFR frame selection, static image overlays, gain, supported duck/loudness, static timed captions and attached fonts | Production delivery still uses v1 (with incremental chunking). `plan_to_slice` keeps `SliceOverlay` low-level matte fields unbridged and rejects `\kf` karaoke (`words`), dynamic grades, motion, HDR, and browser VCM nodes (`Interactive preview` handles track mattes and `\kf` karaoke captions directly) |
| Code Video | Managed Chromium renders approved artifacts under exact-hash approval and configurable isolation (`VIDCRAFT_BROWSER_ISOLATION`, default `ISOLATION_BEST_EFFORT`; `resolve_browser_sandbox` also implements `VIDCRAFT_UNTRUSTED_ISOLATION=ISOLATION_REQUIRED` for `trust_tier="draft"|"external"` in unit/security tests while production callers invoke `"approved"`). `codevideo(action="scaffold")` generates TSX starter compositions with `vidcraft_primitives`; `.d.ts` files are skipped cleanly and Tailwind CLI is only probed when `.css` files exist | Plain Chromium requires the local runtime. Clip speed/effect stacks on VCM, non-sRGB color spaces, and overlapping sequential shared-clip transitions stay gated |
| 3D Code Video | Product Orbit supplies preview and dry-run inputs for a bound GLB with frame-indexed camera, yaw, lighting, translation and scale. The keyless Khronos provider offers five pinned CC0 models | Requires WebGL2 and supported embedded GLB textures. Model meshes use their static pose. Object transforms require a v3 Product Orbit package |
| VCM neighbor transition | One overlay marker can consume one matching native overlap. Static side placement and explicit audio-track timing work | Primary video supplies picture. Route audible source material through an explicit audio track |
| Thumbnails | Pillow stills and managed-browser HTML/TSX capture, editable variants and footage frame binding under unified browser isolation | Browser capture needs managed Chromium; TSX and Tailwind also need their build toolchain |
| Asset acquisition | Live examples for Wikimedia Commons, Internet Archive, Openverse and Production Library. Google Fonts provides a locally searchable pinned OFL catalog. Provider provenance and export credits are recorded | Pexels/Pixabay live verification needs local keys. Review-required and unsupported sources remain subject to license policy |
| Optional media analysis | Local multilingual speech and cross-language transcript search, timestamped CLIP matches, YOLO boxes, classical signals, CPU speech cleanup, and offline Faster Whisper forced alignment (`media/align.py` with repetition-loop suppression) | Configure weights explicitly. Synthetic evaluation only (`human_naturalness_claim: false`); human multi-accent recordings remain unverified |
| Local speech | `speech_synthesize` queues verified WAV synthesis with process-tree cancellation. eSpeak NG is a comparison voice. Optional offline VieNeu Turbo CPU runs via a hardened persistent warm isolated worker (`3.62x` warm speedup, `834.1x` disk cache hit, `3072 MiB` RSS cap, crash auto-recovery, preset allow-list) | Separate local runtimes and an operator-managed model cache are required. Human listening evaluation of naturalness and prosody remains open |
| Director revisions | `inspect_evidence` returns keyframes, bounding-box diffs, and bounded PCM16 audio measurements; `revision_plan` evaluates projected post-edit preflight; `narration_plan` drives karaoke captions and VCM `animation_cues` from verified alignment; `post_edit_qa` and `attach_creative_review` complete post-edit verification | Engine does not judge aesthetics autonomously; narration rejects overflow conflicts cleanly instead of auto-stretching |
| MCP job efficiency | `job_get(..., wait_ms=...)` uses condition-variable waiting with FastMCP progress notifications, `vidcraft://jobs/...` resource updates, and synchronous zero-poll cache hits; verified with Python `mcp.ClientSession`, `fastmcp.Client`, and raw JSON-RPC 2.0 stdio | Non-subscribing clients use bounded `wait_ms` polling |
| Resumable STT | Local Faster Whisper CPU can checkpoint bounded windows and attach the complete transcript for paginated review, preserving word confidence and non-overlapping timestamps | Long-form natural-speech accuracy and human listening evaluation remain open |

## Isolation and platform coverage

Approved package hashes, managed Chromium, trust-tiered isolation policy
(`VIDCRAFT_BROWSER_ISOLATION` + `VIDCRAFT_UNTRUSTED_ISOLATION`), and browser
request/WebSocket guards apply across Code Video preview, timeline delivery,
VCM frame-fx, and thumbnails. On Linux, `bwrap`, `prlimit`, user
`systemd-run` cgroup v2 / delegated cgroup / `/proc` RSS watchdog (`137` kill),
and launcher/PGID exit tracking (`_wait_process_tree_exit`) isolate Chromium
namespaces while `make_driver_launcher` hardens the host Playwright Node driver
with scrubbed environment and `prlimit` (`os_namespace_sandboxed=false`).
Windows ships `WindowsJobObject` (with `JOB_OBJECT_LIMIT_JOB_TIME`), `64-bit`
Win32 memory queries, `restrict_temp_dir_acl()`, and process-tree kill, while
`AppContainer` remains `NOT_IMPLEMENTED`, `ISOLATION_REQUIRED` fails closed with
`SANDBOX_UNAVAILABLE`; native Windows integration is verified on the
nextgen branch (`b8dd908`), while Windows AppContainer/isolation parity
remains open. macOS remains `NOT_VERIFIED`. See the
[Wave 13 security review](engineering/WAVE13_SECURITY_REVIEW.md) and
[Wave 13 release gates](engineering/WAVE13_RELEASE_GATES.md).

CI includes core tests on Linux and Windows. The automatic integration
suite is sharded on Linux with managed Chromium. Manual CI dispatch runs
the sharded integration suite on both systems. [CI workflow](../.github/workflows/ci.yml)

## Evidence

- A separate Linux CPU run used an English query to retrieve timed Japanese,
  Arabic and Hindi cues through MCP and verified cache reuse and reindexing
  after an edit. Whisper Small and Turbo processed synthesized French,
  Spanish, Arabic and Hindi speech. Paused French–Spanish speech produced
  cues in both languages. Recognition still missed words, and one Arabic
  result was repetitive. Segment review flags are available for cases like this.
  [Source review workflow](MCP_WORKFLOW.md#review-source-media)
- A local Linux CPU smoke used cached Whisper Tiny/Small, OpenCLIP ViT-B/32,
  and YOLOv8n. MCP stdio returned the review PNG and timed transcript for a
  video with a delayed audio stream. Whisper Small recognized more of the
  reference text in the synthesized
  Vietnamese sample but both models made errors. CLIP located the bus in a
  two-scene clip and YOLO detected the bus and people in its sample image.
  On this host, processing eight CLIP frames took a median of 0.58 s with
  one frame per inference and 0.37 s in one batch (three runs each).
  In a separate targeted search on the four-second clip, the cold job took
  9.14 s including model load and a warm repeat took 0.08 s. These samples
  do not measure accuracy over production footage.

- MCP stdio verified project creation, image ingest, dry-run and commit,
  preview, storyboard, strict QA, MP4 export with Vietnamese SRT, and ZIP
  handoff for one revision. [Editing and delivery workflow](MCP_WORKFLOW.md)
- The Khronos Avocado GLB was downloaded and checked against its pinned
  byte count and digest. Linux Chromium produced 360×640 transparent
  previews with repeatable out-of-order seeks. A separate regression
  renders a bound GLB through commercial export and checks provenance.
  [Product Orbit workflow](engineering/VIDEO_3D.md#product-orbit-workflow)
- MCP stdio verified the proposed Product Orbit patch, exact-hash trust,
  preview, storyboard, strict QA review token, a vertical MP4 and the editable
  ZIP. The ZIP contains the acquired GLB and the built module.
- Google Fonts was verified over MCP stdio on Linux. Be Vietnam Pro and
  Noto Sans Arabic were downloaded, attached and packaged with both OFL
  notices. The installed wheel includes the offline index and its notices.
  [Asset provider guide](ASSET_PROVIDERS.md#google-fonts)
- [Preview parity and latency](engineering/WAVE9_PREVIEW_BENCHMARKS.md)
- [Acquisition and the commercial-policy production demo](engineering/WAVE10_KEYLESS_ASSETS.md#production-library)
- [VCM media slot contract](VCM_MEDIA_SLOTS.md), [VCM maintenance assessment](VCM_MAINTENANCE.md) and [speech cleanup evidence](AUDIO_CLEAN.md)
- [Outstanding engineering work](engineering/NEXT_ACTIONS.md) and [checkpoint history](engineering/HISTORY.md)

- Audio-only export keeps the authored project duration; with opt-in `audio_crossfade` it applies the fade/shift and leaves trailing silence equal to the folded overlap.

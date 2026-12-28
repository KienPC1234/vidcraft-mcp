# Engineering priorities

Use [current status](../STATUS.md) for verified behavior and
[engineering history](HISTORY.md) for past checkpoints.

## Nextgen architecture reset (2026-12-27)

**Architecture decision:** Option C — capability-based hybrid engine. FFmpeg
remains the delivery backend; VCM remains the supported lightweight/legacy
content type; Remotion is an optional **experimental** React/TSX adapter
(packaged as a `.vcm` extension, exact-hash trusted, Linux-isolated worker).
See [Remotion guide](../REMOTION_OPTIONAL.md). P00–P12 remain historical
inputs, not an automatic implementation queue.

| Tier | Priority | Acceptance evidence |
|---|---|---|
| 0 Foundation | Fix remaining correctness/security debt: one canonical commit path (`app.transactions.commit_ops` vs MCP patch), single safe-area source, TrustStore locking (done), remove tracked bytecode/dependency drift (done) | **Phase 2 done:** both entrypoints share `app.transactions.execute_timeline_transaction` with parity/security tests (`tests/test_phase2_timeline.py`); `design_tokens`/`creative_qa`/aspect presets read safe margins from `resources/formats.yaml` (`tests/test_phase2_quality.py`). |
| 0 Foundation | Keep preview/export performance gains measured: cache hit hot path, probe cache, V1 seek extraction, incremental chunk reuse | re-run Wave 9 / Wave 13 preview + incremental benchmarks on the same host; no stale cache or pixel regressions |
| 1 Differentiation | Harden optional Remotion adapter: persistent browser worker for repeated stills (<1 s target), GPU/`gl` experiments, cross-platform sandbox, render-quality QA (yuvj420p → yuv420p decision), license/telemetry docs | **Phase 2 progress (Linux):** bounded persistent per-project still worker measured **0.58–0.62 s** warm inside `bwrap` on the 640×360 smoke (1080p showcase 1.17–1.40 s, not <1 s); `renderMedia` normalized to `yuv420p/tv/bt709`; bundle cache publish locked/atomic with runtime-keyed dirs; Player asset/CSS imports fixed; wheel needs `VIDCRAFT_REMOTION_RUNTIME`. Remaining: native Windows/macOS E2E, GPU/WebGL adoption decision, P2 hardening items listed in `REMOTION_EVALUATION.md` §8.10. |
| 1 Differentiation | Expand creative component library only when component reuse/quality is demonstrated; keep 10 high-quality components instead of shallow templates | contact-sheet review, Vietnamese diacritics checks, editable schema coverage |
| 1 Differentiation | Close render-based Creative QA gaps (actual frame caption overflow, contrast, safe-zone, missing glyphs) and distinguish deterministic vs heuristic findings | **Phase 2 start:** rendered golden gradient/bars fixture verifies HD levels/gradient/BT.709 tags; safe-margin single source done. Remaining: lower-third/caption clipping and Vietnamese rendered-glyph goldens, advisory-only render sampling. |
| 2 Creator experience | Agent workflow efficiency: consistent envelopes (Director fixed), bounded waits/poll metadata, structured job failures, shared Simple/Full app services | MCP calls and end-to-end latency benchmark, no duplicate preflight |
| 2 Creator experience | Studio integration for the Remotion Player preview and editable props as an optional panel; brand/template kits already exist | opt-in loopback UI verification; no Remotion runtime required for core Studio |
| 3 Production workflows | Text-based editing/podcast shorts/batch production already exist; harden with real media evaluation instead of adding surface | measured accuracy, human review, failure recovery |
| 4 Expansion | Additional providers, marketplace/plugin SDK, hosted/uploaded Remotion code | deferred until licensing review and demand evidence |

**Phase 3 (2026-12-28) architecture simplification:** the Phase 2.5 cleanup
is complete on `refactor/phase3-architecture-simplification`: five dead
modules (~1,041 lines) removed after preserving `_safe_background`;
`render/codevideo_render.py` split into contract/prepare/fx modules with
unchanged public contracts and cache keys; Remotion restored-source cache is
validated against the verified package lock; corrupt TrustStore writes and
POSIX chunk-lease contention fail closed; Simple/Full export share one
single-snapshot preflight plan; QA blocks backend/runtime mismatches; and an
opt-in real Remotion timeline E2E test covers trust, export, reopen and prop
re-edit. Remaining: assign an explicit owner/expiry decision for the frozen
optional Remotion adapter, keep shared `.vcm` infrastructure engine-agnostic,
and separately evaluate the deferred performance-focused items (V1 bounded
reference window, rendered-frame creative QA goldens, hardware-encoder VUI
goldens). Freeze policy and evidence are in
[architecture/README.md](../architecture/README.md#creative-engine-policy-phase-3)
and [STATUS.md](../STATUS.md); matched 640×360 benchmarks remain in
[REMOTION_EVALUATION.md §8.12](REMOTION_EVALUATION.md).

**Stop expanding:** VCM React-like primitive/component surface (duplicates
Remotion); new MCP tools for one-off actions (extend existing typed actions);
second timeline/project/cache/job systems; YAML mirrors; default heavy ML or
browser dependencies.

**Deferred:** P12 marketplace/plugin SDK; hosted Remotion rendering service;
browser-side `@remotion/web-renderer` delivery (evaluated from official docs
only, not implemented); OCIO adapters on stock FFmpeg; 4K/GPU parity claims
without hardware-specific native verification.

## Historical priorities (pre-reset)

| Priority | Work | Acceptance evidence |
|---|---|---|
| 1 | Validate native Windows preview, export, jobs, project storage, fonts and browser workflows | Recorded CI runs or equivalent native test runs on the current revision |
| 2 | Extend the Linux standalone Chromium wrapper to delivery and validate Windows isolation | Real wrapper, driver and process-tree budget evidence with typed refusal on missing prerequisites |
| 3 | Expand V2 parity one delivery case at a time | V1/V2 artifact comparison for frame count, timing, pixels and audio before promoting a feature |
| 4 | Extend VCM transition coverage for shared neighbors and dynamic styling | Playback evidence for chained transitions, static and dynamic placement, and explicit audio-track timing |
| 5 | Verify configured Pexels and Pixabay paths | Live search, verified acquisition, and stored rights evidence without logging credentials |

Use the [regression commands](../../CONTRIBUTING.md#checklist-before-pr).
Record supported subsets or newly verified platforms in [current status](../STATUS.md).

## Editor and workspace follow-up

| Order | Work | Acceptance evidence |
|---|---|---|
| 1 | Verify Windows editor and browser handoff | Exercise nested ZIP restoration, reviewed export, PNG resources and GLB compositing on a native Windows runner |
| 2 | Extend direct frame compositing | Verify multiple 2D and 3D overlays, native transitions and libass captions against the delivery renderer before enabling fast paths |
| 3 | Measure 3D timeline scrubbing performance | Report cold and warm P50/P95 capture time at vertical delivery sizes and identify browser or asset decode bottlenecks |
| 4 | Expand camera and animation controls | Verify editable object motion and a video-texture template with fixed frame timing |

See the [3D Code Video guide](VIDEO_3D.md) for Product Orbit and the remaining
3D features and verification.

## Media intelligence follow-up

| Order | Work | Acceptance evidence |
|---|---|---|
| 1 | Benchmark STT on consented English and Vietnamese footage with varied accents, noise and mixed speech | Report WER/CER, timing error, latency, and peak RAM for Tiny, Small and a higher quality tier before choosing defaults |
| 2 | Verify resumable STT on natural recordings and evaluate forced alignment | One-hour CPU memory and resume evidence, seam review, word alignment error |
| 3 | Sample CLIP around shot changes and benchmark multilingual transcript retrieval | Measure top-k moment recall and seek error on brief subjects and timestamped transcripts with queries in different languages |
| 4 | Evaluate OCR and speaker diarization as separate local backends | Record per-language OCR accuracy and timestamped speaker-turn errors with provenance and review cues |

Mixed-language speech decoding records a transcript-level language tag.
Per-cue language attribution for code-switched speech needs its own
ground-truth evaluation before the engine can emit it.

## Wave 12 follow-up (completed in Wave 13)

- [x] Expanded direct preview parity (`v2-slice` / `v2-vcm-overlay`) to image and luma-video track mattes, static and `\kf` karaoke ASS captions, and up to 6 simultaneous VCM layers with pooled Chromium reuse.
- [x] Added non-systemd Linux RSS watchdog, `delegated_cgroup_dir()` probe, `VIDCRAFT_UNTRUSTED_ISOLATION` default enforcement, and Playwright driver `prlimit` / PGID teardown.
- [x] Built `inspect_evidence` multimodal Director review, `codevideo(action="scaffold")` primitives, Tailwind probe hang fix, and live autonomous LLM agent benchmarks (Categories A-E).

## Wave 13 follow-up

| Order | Work | Acceptance evidence |
|---|---|---|
| 1 | Verify Wave 13 candidate SHA on native Windows CI and evaluate AppContainer | Full Windows integration shard run, native `WindowsJobObject` / ACL / VieNeu worker checks, and AppContainer feasibility verdict |
| 2 | Conduct blind human listening evaluation on natural VI/EN recordings | Native rater scores across Northern/Central/Southern Vietnamese and mixed code-switching using exported listening sheets |
| 3 | Add native Playwright Node driver OS namespace sandbox option where userns policy permits | OS-level isolation beyond scrubbed environment and `prlimit` |
| 4 | Improve Cat D & Cat E autonomous visual layout heuristics (GLB prism framing and lower-third caption hints) | Follow-up independent visual review achieving `approved` across all autonomous categories |
| 5 | Benchmark long-form 30-minute timeline soak (`VIDCRAFT_SLOW_TESTS=1`) on target production runner | Recorded RSS, FD count, incremental cache eviction, and export timing |

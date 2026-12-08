# WAVE 9 task ledger (interactive preview + strict preflight checkpoint)

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Base: `d6255e7ea6cee8d08b2ff500e61ae4b265fc8ebe` (master after Wave 8).
Worktrees: `/tmp/opencode/wt-wave9-preview` (`feat/wave9-preview`, commit
`635e360`), `/tmp/opencode/wt-wave9-assets` (`feat/wave9-assets`, commits
`3b13efe` + `d4151e2`), `/tmp/opencode/wt-wave9-integrate`
(`feat/wave9-integrate`, code HEAD `3e44d30`, docs HEAD `f4d5a10`; integration
commits `9c6b87b`, `90e8571`, `f669173`, `7772948`, `1df2b8e`, `5db5cf2`,
`c469d13`, `3ec8139`, `fe38999`, `2f9683d`, `122b614`, `5b125be`, `b1e973e`,
`3e44d30`, `f4d5a10`, `66644cb`, `cbd45cb`). Squash-merged into local
`master`; no push.

## Task board

| ID | Task | Pri | Status | Evidence |
|---|---|---|---|---|
| W9-01 | Baseline audit + frozen contracts | P0 | VERIFIED | HEAD matched `d6255e7`; ruff/mypy clean; full baseline suite completed with 0 failures/5 env skips (collected 1335); `WAVE9_CONTRACTS.md` |
| W9-02 | Unified project frame evaluator | P0 | VERIFIED | `preview/evaluator.py` `render_project_frame`; v2 single-frame path + content-addressed v1 fallback; `tests/test_wave9_preview_frame.py` 7 tests |
| W9-03 | V1/V2 backend selection | P0 | VERIFIED | `_build_v2_spec`/`plan_to_slice` subset, explicit `limitations`, captions/VCM/grades refused by v2 then v1; no third renderer (`compose_slice_frame` reuses `_compose_output_frame`) |
| W9-04 | Frame parity tests | P0 | VERIFIED | `tests/test_wave9_preview_parity.py`: v2 vs real v1 export mean-abs ≤14 on 0/10/19/20/25/29/30/40/49; v1 caption fallback vs export ≤20 |
| W9-05 | Revision-aware preview cache | P0 | VERIFIED | `preview/cache.py`; content-addressed, sidecar SHA-256/PNG/size validation, atomic publish, bounded eviction; 6 tests |
| W9-06 | Incremental invalidation | P0 | VERIFIED | `preview/signature.py`; audio/off-frame text no-op, transform re-key, transition endpoints, nested sequences, asset SHA-256/VCM bindings; VCM trust checked before hit; tests in frame + cache suites |
| W9-07 | Preview priority scheduler | P0 | VERIFIED | `preview/scheduler.py`; interactive > background, aging, coalescing, bounded queues, shutdown cancellation, background cannot evict interactive; 14 scheduler/transport tests |
| W9-08 | Cancellation + session lifecycle | P0 | VERIFIED | latest-wins cancels running stream; session idle expiry/close; scheduler shutdown cancels a running job; tested |
| W9-09 | Interactive scrubbing API | P0 | VERIFIED | MCP `preview` action `frame`; result carries backend/cache/stale/limitations/path/inline; `test_mcp_preview_tool_and_revision_conflict` |
| W9-10 | Local preview transport | P1 | VERIFIED (loopback only) | `preview/transport.py`; token, loopback-only, three routes, bounded concurrency, typed errors; transport tests. No GUI client shipped |
| W9-11 | Pexels search adapter | P1 | IMPLEMENTED / OFFLINE-TESTED | `providers/pexels.py`; normalization, resolve video→photo, 429 mapping; `test_pexels_*` (5). Live key NOT_VERIFIED |
| W9-12 | Pixabay search adapter | P1 | IMPLEMENTED / OFFLINE-TESTED | `providers/pixabay.py`; image/video normalization, item cache resolve, key never echoed, 429; `test_pixabay_*` (5). Live key NOT_VERIFIED |
| W9-13 | Asset discovery contract | P1 | VERIFIED (offline) | `providers/contracts.py` + `WAVE9_CONTRACTS.md` §4; deterministic ranking/cache/pagination tests |
| W9-14 | License/provenance policy | P0 | VERIFIED (offline) / live pending | `providers/service.py` approve/acquire; `DENIED`/`UNKNOWN` refused, `REVIEW_REQUIRED` needs opt-in; manifest provenance; strict preflight license gate incl. commercial intent + nested projects |
| W9-15 | Safe remote acquisition | P0 | VERIFIED (offline security tests) / live pending | `providers/http.py` IP-pinned HTTPS, redirect revalidation, caps; `test_wave9_acquisition` 17 tests incl. localhost/private/redirect/oversize/HTML/MIME/quota |
| W9-16 | Approved asset ingest | P1 | VERIFIED (local integration) | staging + SHA-256 + `ingest_local` + manifest `provenance` + quota; `test_acquire_allowed_ingests_and_writes_provenance`, MCP `test_wave9_asset_mcp` |
| W9-17 | Director asset-selection contract | P1 | VERIFIED | `director` tool `plan_assets`: derives requirements from missing footage, searches keyless providers, returns license/creator/ranking metadata without downloading; `tests/test_wave9_director_assets.py` |
| W9-18 | Director EDL integration | P1 | VERIFIED (keyless live) | `director acquire_assets` → real manifest ids → `edit_plan` → `timeline_patch` → `preview` → strict QA → real export; Demo A below |
| W9-19 | QA-guided revision workflow | P1 | PARTIAL | `qa_inspect(strict=true)` exposes typed codes + `allow_fallbacks`; automatic revision-plan generation is still agent-owned |
| W9-27 | Asset discovery E2E | P0 | VERIFIED for keyless live / keyed NOT_VERIFIED | Live Wikimedia/IA/Openverse search; Demo A live Wikimedia acquisition + full edit/export; Pexels/Pixabay still need keys |
| W9-29 | Director production E2E | P0 | VERIFIED for keyless live | Demo A: search → approve/acquire → brief → EDL → patch → preview → strict QA → MP4 (640x360, 2.6 s, 224,118 B) |
| W9-20 | Strict preflight policy | P0 | VERIFIED (offline) | `render/preflight_strict.py`; no-op effects, all transition hard-cut variants, LUT/font, masks, ramps; commercial/nested license gate; `render_export(strict=true, commercial=...)` refuses before queueing; `qa_inspect(strict=true)`; 10 tests |
| W9-21..24 | Audible VCM transitions / alpha / motion-masks / shared-clip | P1/P2 | NOT_STARTED | Wave 8 typed refusals unchanged |
| W9-25 | Preview performance benchmarks | P0 | VERIFIED (same host) | `bench/bench_wave9_preview.py`; 640x360: cold 21.96 ms / warm 2.43 ms / seq 10.81 ms / random 18.46 ms; 1080p: cold 130.34 ms / warm 2.90 ms / seq 69.57 ms / random 105.08 ms; report `WAVE9_PREVIEW_BENCHMARKS.md` |
| W9-26 | Browser/decoder resource benchmarks | P1 | PARTIAL | Decoder pool reused; peak RSS 207.2 MB at 640x360, 928.7 MB at 1080p in preview bench; no Chromium preview bench |
| W9-28 | Live scrubbing E2E | P0 | PARTIAL | MCP + loopback frame requests and revision invalidation tested; real demo `bench/demo_wave9_preview.py` at `/tmp/vidcraft-wave9-demo-b` (v1 fallback; no VCM); no packaged UI |
| W9-30 | Hybrid VCM E2E | P1 | NOT_STARTED | — |
| W9-31 | Security review | P0 | VERIFIED (preview + asset offline) | `WAVE9_SECURITY_REVIEW.md`: loopback transport, cache, strict preflight, SSRF/DNS pinning/redirects/caps; live provider behavior not exercised |
| W9-32 | Clean installation verification | P0 | PARTIAL | `uv build` sdist+wheel; clean venv install at `/tmp/opencode/wave9-clean-venv` imports `preview`, `providers`, `preflight_strict`, `asset_provider`; wheel contains new modules; `vidcraft-doctor` GREEN. Model inference in that clean venv was not re-run in this checkpoint (Wave 8 evidence stands) |
| W9-33 | Cross-platform verification plan | P1 | NOT_VERIFIED | Linux only; Windows/macOS not run |
| W9-34 | Documentation + capability matrix | P0 | VERIFIED | `WAVE9_CONTRACTS/ASSET_POLICY/DIRECTOR_WORKFLOW/TASK_LEDGER/CAPABILITY_MATRIX/RELEASE_GATES/SECURITY_REVIEW/PREVIEW_BENCHMARKS` + STATUS/NEXT_ACTIONS/README/skills |
| W9-35 | Final release-gate review | P0 | VERIFIED (internal) | `WAVE9_RELEASE_GATES.md` records PARTIALLY_VERIFIED; independent reviewer P0/P1 fixed and covered by tests; residual items documented |

## Key decisions

- **One frame primitive, not a third renderer.** `compose_slice_frame`
  composes one output frame with the same `_frame_plan` +
  `_compose_output_frame` functions as the streaming v2 render. Captions are
  explicitly refused there because the production path burns them after
  encoding; the evaluator falls back to v1.
- **Output-frame clock.** `frame_index` follows the exported/preview clock so
  transition interiors compare 1:1 with production frames; `authored_frame` is
  informational and `None` inside a blend.
- **Content identity, not revision.** A revision alone never invalidates or
  reuses a frame; the signature covers visible bodies + timing + asset bytes.
- **Compiled-spec cache.** Rebuilding the v2 plan on every request cost
  ~225 ms warm; a bounded content+path+sequence keyed spec cache dropped warm
  scrub to 2.43 ms. Frame correctness still rides the disk cache signature.
- **Separate preview worker.** The delivery job manager keeps one FIFO worker;
  previews run on an explicitly bounded priority worker so an export cannot
  block a scrub and a scrub cannot preempt an export.
- **Strict mode is opt-in.** Existing exports are byte-compatible by default;
  `strict=true` turns named silent-loss warnings into recoverable PREFLIGHT
  errors, with `allow_fallbacks` as the explicit escape hatch.

## Wave 9G Director asset integration (this checkpoint)

- New MCP tool `director` with `plan_assets` and `acquire_assets`.
  - `plan_assets` derives requirements only from footage entries missing an
    `asset_id`, searches approved providers, returns compact candidates with
    license/creator/page/ranking metadata; never downloads.
  - `acquire_assets` takes explicit `{requirement_id, provider,
    provider_asset_id}` selections, runs the normal approve/acquire/ingest
    path, and returns a copy of the brief with real manifest asset ids. It
    never writes the timeline; the agent continues with `edit_plan` and
    `timeline_patch`.
- `tests/test_wave9_director_assets.py` covers requirement derivation,
  per-requirement provider errors, acquisition → valid `EditBrief`, denied
  selections, MCP surface, and a JPEG full-range delivery regression
  (`yuvj420p` → `yuv420p`).
- Demo A ran live with keyless Wikimedia assets: two JPEGs acquired, brief
  compiled, timeline patched, five preview frames rendered, strict QA passed,
  and a real 640x360/2.6 s MP4 exported (224,118 B).
- Delivery fix: the final SDR graph now normalizes range (`scale
  out_range=tv` + `format`) and `color_range=tv`, so full-range JPEG/PNG
  sources produce the requested `yuv420p` delivery instead of failing QA with
  `yuvj420p`.

## Test evidence (this host)

- `uv run ruff check src tests` → clean (preview branch, 152 source files mypy).
- `uv run mypy src` → clean.
- New suites: `test_wave9_preview_frame.py` 11,
  `test_wave9_preview_cache.py` 6, `test_wave9_preview_scheduler.py` 13,
  `test_wave9_preview_parity.py` 2, `test_wave9_preview_export.py` 1,
  `test_wave9_strict_preflight.py` 10, `test_delivery_surface.py` 2.
- Asset suites: `test_wave9_providers.py` 24 functions +
  `test_wave9_acquisition.py` 14 functions (parametrized → 41 executed),
  `test_wave9_asset_mcp.py` 4 → **45 passed** (offline HTTP mocks; no live
  provider call).
- Combined Wave 9 focused + surface + provider run: **110 passed**.
- Director asset suite: `test_wave9_director_assets.py` 7 tests (requirements,
  plan, provider errors, acquire→valid brief, denied selection, MCP surface,
  JPEG range delivery); targeted render/golden suites (`test_golden_m1`,
  `test_render_parity`, `test_wave8_xfade`, `test_wave8_v2parity`,
  `test_delivery_qa`, `test_hybrid_vcm_render`, `test_post_export_qa`,
  `test_audio_bed`) **68 passed**.
- Existing V2/render suites re-run green: `test_render_ir_v2`,
  `test_expansion_executor_v2`, `test_render_compile`, `test_delivery_surface`,
  `test_wave8_xfade`, `test_wave8_v2parity`, `test_wave2_parity`.
- Full integrated suite on `1df2b8e` (preview + providers + both MCP tools +
  docs): **1410 collected, exit 0, 5 environment-gated skips** (1405 passed,
  0 failed). Wave 9G adds the Director asset workflow + JPEG delivery regression: the
  branch collects **1441**, exit 0, environment-gated skips only, 0 failed.
- `uv build` produced sdist+wheel; wheel contains `preview/*`, `providers/*`,
  `preflight_strict`, `asset_provider`; `vidcraft-doctor` GREEN.

## Demo evidence (this checkpoint)

| Demo | What ran | Artifact/evidence |
|---|---|---|
| B — Interactive scrubbing | Real 640x360 project (2 videos, image overlay, caption, crossfade); random frames, repeat cache hit, caption/transform edit → revision 2, real v1 export | `bench/demo_wave9_preview.py`; `/tmp/vidcraft-wave9-demo-b/report.json`, `frames/`, `exports/demo_b.mp4` (19,676 B). **VCM animation not included**; all requests used the v1 fallback because captions are present |
| C — Preview while export runs | Real 8 s 640x360 export via `render_export` + MCP `preview` frame while the delivery worker is busy; both complete; output probed 640x360/8 s | `tests/test_wave9_preview_export.py` |
| A — Asset discovery → video | **Live keyless:** Wikimedia search → ALLOWED acquisition (2 JPEGs) → `edit_plan` brief → EDL → `timeline_patch` → 5 preview frames → strict QA → real MP4; 640x360, 2.6 s, 224,118 B | `bench/demo_wave9_asset_to_video.py`; `/tmp/vidcraft-wave9-demo-a/report.json`, `frames/`, export. `discover_acquire_sec 10.83`, `export_sec 13.83`; strict QA ok (one non-blocking audio-bed xfade warning) |
| D — AI Director | Live Demo A uses the new `director` plan/acquire actions plus `edit_plan`; Wave 8 brief→export E2E remains green | `tests/test_wave9_director_assets.py`, `bench/demo_wave9_asset_to_video.py`, `tests/test_wave8_director_e2e.py` |
| E — Hybrid VCM | Not produced in Wave 9 | typed refusals unchanged from Wave 8 |

## Independent review (read-only explore agent) — findings and disposition

The reviewer audited the integrated diff at `fe38999` and found real cache
identity and strict-license gaps. Fixed before the final checkpoint:

- **P0 transition-window cache identity**: output frame 25 could reuse a
  cached blend after editing the incoming clip because the signature used the
  authored clock. Fix: both endpoints of every transition are included in the
  frame signature; regression test edits the incoming clip inside the blend
  and expects a cache miss/new pixels.
- **P0 nested-sequence invalidation**: parent frames ignored mounted project
  edits. Fix: `frame_dependency_signature(..., sequences=...)` includes nested
  project content + nested asset stamps; regression test.
- **P0 strict license bypass**: commercial intent could not be set through
  MCP, and nested assets were not license-checked. Fix: `commercial` exposed
  on `render_export`/`qa_inspect`, inferred from project policy **and**
  commercial `intended_use` provenance, recursively checks mounted projects;
  tests for MCP commercial override, commercial provenance and nested DENIED.
- **P1 VCM trust revocation**: cached VCM pixels could survive revocation.
  Fix: trust is checked before any cache hit; regression test.
- **P1 preview fallback silence**: v1 fallback did not surface QA warnings/
  blocks. Fix: `qa.preflight` warnings/blocks are appended to `warnings`/
  `limitations`; test with a no-op effect.
- **P1 stateless cancel**: a timed-out stateless preview could cancel all
  stateless previews. Fix: empty stream key is never cancelled; test.
- **P1 strict hard-cut/LUT gaps**: added `TRANSITION_HANDLE_SHORT_AS_CUT`,
  `TRANSITION_GAP_AS_CUT`, `LUT_*`, `FONT_UNVERIFIED` to strict blocks; test.
- **P1 scheduler fairness**: background cannot evict queued interactive;
  empty-stream cancel is a no-op; test.
- **P2 hardening**: running job cancelled on shutdown; stateless latest-wins
  scoped to sessions; cross-project cache key includes project id; bounded
  reference/artifact disk pruning; Pixabay item TTL; OGG/Opus audio extension;
  spec-cache overlay/schedule bounds.
- Residual accepted: live provider gate NOT_VERIFIED; synchronous acquisition;
  quota/provenance crash window; `safe_fetch` first-address pin + identity
  encoding; transport `/health` anonymous; no packaged GUI client; VCM visual
  E2E not produced.

## Remaining blockers

1. Merge/review the asset provider branch; live Pexels/Pixabay verification is
   still required for Gates E/F.
2. Director candidate selection/acquisition integration.
3. VCM hybrid Wave 9 items and packaged Level 2 client demo.
4. Windows/macOS and clean-wheel re-run before any public beta claim.

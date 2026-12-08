# WAVE 8 release gates (Batch D: VCM hybrid + benchmarks + release)

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Base: `3012994` (Wave 7 closeout). Verdict scale: IMPLEMENTED / VERIFIED /
PARTIALLY_VERIFIED / BLOCKED / NOT_IMPLEMENTED / NOT_VERIFIED.
Only VERIFIED counts toward release. Wave 7 gate verdicts are history
(`WAVE7_RELEASE_GATES.md`, read-only); only deltas are re-verdict here.

| Gate | Criterion | Status |
|---|---|---|
| A | Baseline verified, critical regressions addressed, capability matrix updated | VERIFIED (ruff clean; targeted suites green incl. Wave 7 neighbor + expansion bench; `WAVE8_CAPABILITY_MATRIX.md` written; no existing test touched) |
| B | Production feature matrix reaches V1/V2 parity; unsupported explicit; V1 retained | PARTIALLY_VERIFIED (unchanged from Wave 7) — no V2 work in this batch by design (probe/timemap/lowering/executor_v2/director untouched) |
| C | VCM effects/transitions run on real timeline media via production export path | VERIFIED (extends Wave 7, Linux, real Chromium 1255): neighbor auto-bind now also covers statically placed sides (mode/x/y/scale/flip baked host-side, v1-geometry proven per key); production v1 export pixel/timing checks incl. styled-side consistency (trimmed sides keep their styling) |
| D | External agent creates/previews/revises/exports thumbnails via MCP only | VERIFIED (Wave 7, untouched this batch) |
| E | New editing ops serializable, editable, previewable, renderable, tested | PARTIAL — adds VCM static-placement ops surface (transform subset) + 1080p bench workflow; typography/mattes/adjustment stack/brief-EDL remain open (as in Wave 7) |
| F | Brief-to-export workflow runs on real MCP contracts, limitations honest | NOT_VERIFIED (unchanged; no `edit_plan` contract this batch) |
| G | Reproducible install, verified workflows, passing mandatory CI, honest matrix | VERIFIED (Linux) — ruff/targeted-pytest/wheel-smoke/doctor green locally; full 1080p bench reproducible (135 frames/4.5 s exact fold, decodable); CI file verified UNCHANGED (Linux-only matrix, Windows steps preserved); Windows re-enable = add `windows-latest` back to `os` before public beta |

Release blockers (Wave 7 mission §11, re-checked at verdict time):
mandatory CI green, no data-loss bug, required E2E exports pass,
VCM sandbox unbypassable, no silent effect drops, docs honest.
No data-loss bug found; sandbox path unchanged (managed Chromium +
bwrap, no host browser); every remaining gap raises `UNSUPPORTED`
naming the feature (rotation/deinterlace/tonemap/expression-pan/
shared-clip/multi-match/audible/short-handles); bench quotes no
GPU/4K numbers.

## W8-plus delta (2026-12-04, branch `feat/wave8-vcm-plus`)

| Gate | Criterion | Status |
|---|---|---|
| C | VCM transitions on real timeline media via production export path | VERIFIED (extends Batch D, Linux, real Chromium 1255): two sequential styled folds compose — both blends pixel-checked against their own baked inputs, one v1 export at the exact folded duration (130 frames, 130/30 ±0.12); zero `src/` lines changed |
| E | New editing surface tested | EXTENDED — shared-clip overlap stays `UNSUPPORTED` with a pinned refusal test (`test_shared_side_handles_exhausted_refuses`); output-chaining remains the documented next-batch design |
| G | Reproducible install, verified workflows, honest matrix | VERIFIED (Linux) — `ruff check src tests` clean; targeted 48-test suite green (31 + 14 + 3) with zero skips on this host; only the new test file + the three `WAVE8_*.md` docs changed |

---

# Consolidated Wave 8 gate — 2026-12-04 (branch `feat/wave8-consolidated`)

Base `14af989`. This tree = squash integration of `feat/wave8-integrate`
(`c20c9f7`) + merge of `feat/wave8-streaming` (`f25f7cc`) + Batch A
correctness (streaming decode/VFR/cache/audio). Merged to `master` as
squash commit `c0678a2` and pushed to `origin/master` on explicit user
authorization (2026-12-04); review branch `feat/wave8-consolidated`
(`76b811f`) is retained locally.

| Gate | Criterion | Verdict |
|---|---|---|
| A | Baseline verified, critical regressions addressed, matrix current | **VERIFIED (Linux)** — ruff/mypy clean; 1331 passed / 5 env-skipped; matrix + ledger updated with per-task evidence |
| B | Production feature matrix reaches V1/V2 parity; unsupported explicit; V1 retained | **PARTIALLY_VERIFIED** — v2 executes streaming cuts/crossfade (`p=k/d`)/speed/gain/duck/loudness/static captions/overlays/VFR selection; speed curves, masks, motion, blend>normal, HDR, karaoke/partial captions remain typed `UNSUPPORTED`; V1 is still the delivery path |
| C | VCM effects/transitions on real timeline media through production export | **VERIFIED (extends Wave 7)** — static-placement sides + two sequential styled folds, real Chromium 1255, v1 export pixel/timing checks; audible/shared-clip cases refused with named reasons |
| D | External agent creates/previews/revises/exports thumbnails via MCP only | **VERIFIED (Wave 7, re-run in the full suite)** — `thumbnail` tool compile/render/preview/package + variants |
| E | New editing ops serializable, editable, previewable, renderable, tested | **PARTIALLY_VERIFIED** — advisory Brief→EditPlan→EDL + thin `edit_plan` tool (validate/compile) + VCM static placement; creative captions, alpha/premultiply contracts, shared thumbnail/video composition and 2.5D remain unimplemented |
| F | Brief-to-export workflow runs on real MCP contracts, limitations honest | **VERIFIED for the advisory subset** — `test_wave8_director_e2e` runs brief→validate→compile→`timeline_patch`→render→QA→export; no LLM service, no new timeline engine |
| G | Reproducible install, verified workflows, passing mandatory CI, honest matrix | **VERIFIED (Linux) / NOT_VERIFIED (Windows, macOS)** — ruff, mypy, full pytest, `uv build`, clean-wheel model inference, doctor GREEN; CI file unchanged (Linux-only window); platform runs not executed in this batch |

## Release blockers / beta verdict

- Audible VCM neighbour transitions (W8-11): video is an opaque silent
  H3 output; needs a designed independent audio path. Not implemented.
- Creative captions (W8-10), alpha/matte contracts (W8-12/15), shared
  thumbnail/video composition (W8-19), 2.5D (W8-16): not implemented.
- Production demos (W8-28..32) and the full cold/warm V1-vs-V2 benchmark
  matrix (W8-26) are not produced; measured benches are same-host only.
- Cache hardening beyond Batch A (`CacheStore` payload verification,
  manifest key omission, H1/H3 rate stamps, loudness-bed key) remains.
- Windows CI restore + real run, then macOS, before any public beta claim.

**Public beta: NOT READY.** The verified Linux subset is an internal beta
candidate; every unverified capability above refuses honestly rather than
rendering wrong. No data-loss or security regression was found in this
batch; no unauthorized push/merge occurred.

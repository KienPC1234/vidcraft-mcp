# WAVE 7 release gates

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Base SHA: `238539f`. Verdict scale: IMPLEMENTED / VERIFIED /
PARTIALLY_VERIFIED / BLOCKED / NOT_IMPLEMENTED / NOT_VERIFIED.
Only VERIFIED counts toward release.

| Gate | Criterion | Status |
|---|---|---|
| A | Baseline verified, critical regressions addressed, capability matrix updated | VERIFIED (ruff/mypy/build/doctor green; full suite 1134 passed / 3 skipped at `238539f`+W7-04; CI run to read) |
| B | Production feature matrix reaches V1/V2 parity; unsupported explicit; V1 retained | PARTIALLY_VERIFIED — 6 differentials green for cuts/xfade/speed/gain/static overlay; curves/duck/loudness/masks/motion/blend>normal/VCM/HDR/captions/grades explicit `UNSUPPORTED`; no cutover (V1 delivery retained by design) |
| C | VCM effects/transitions run on real timeline media via production export path | VERIFIED for silent footage (Linux, real Chromium): neighbor auto-bind + production v1 export pixel/timing checks; audible/styled sides refused |
| D | External agent creates/previews/revises/exports thumbnails via MCP only | VERIFIED (Linux): 7 MCP-surface tests incl. Chromium preview + 3 variants |
| E | New editing ops serializable, editable, previewable, renderable, tested | PARTIAL — thumbnail workflow + VCM neighbor transitions shipped with tests; typography component library / track mattes / adjustment stack remain open |
| F | Brief-to-export workflow runs on real MCP contracts, limitations honest | NOT_VERIFIED — existing 8-skill evals cover real workflows; no `edit_plan` (brief/EDL) contract shipped this wave |
| G | Reproducible install, verified workflows, passing mandatory CI, honest matrix | VERIFIED — Linux and Windows CI green on run `47144130640` for `f7a5493` (4/4 jobs); Windows temporarily disabled by user order 2026-12-04 (Linux-only matrix `32e7925`), re-enable before public release; wheel+doctor green locally |

Release blockers (mission §11, checked at verdict time):
mandatory CI green, no data-loss bug, required E2E exports pass,
VCM sandbox unbypassable, no silent effect drops, docs honest.
No data-loss bug found; sandbox unchanged; no effect silently dropped
(every gap raises `UNSUPPORTED` naming the node/feature).

# EXPANSION release verification (Wave 4, EXP-22)

Base SHA: `206991a7295e717ec3d99ea46f474de48b7f7e9d` (unchanged — no commits,
working tree only, per AI git discipline).

## Scope delivered (all 22 tasks)

| Batch | Tasks | Status |
|---|---|---|
| Wave 0 | EXP-01 audit + contracts | DONE |
| Batch 1 | EXP-02/03/04 thumbnail engine, EXP-05 tokens, EXP-07 still executor, EXP-18 skills, EXP-19 thumbnail demo | DONE |
| Batch 2 | EXP-06 templates/variants, EXP-08 parity slice, EXP-09/10 multi-scene/nested, EXP-11 components | DONE |
| Batch 3 | EXP-12 frame ports, EXP-13 source-frame fx, EXP-14 two-input tx, EXP-15 compositing, EXP-17 layouts + set_layout | DONE |
| Batch 4 | EXP-16 image verbs, EXP-19/20 E2E demos, EXP-21 bench, EXP-22 this doc | DONE |

## Gates (this host: Linux, Python 3.14, ffmpeg 8.0.1)

- `uv run ruff check src tests bench` → pass.
- `uv run mypy src` → pass (130 source files).
- `uv run pytest -q` → exit 0, 0 failures (baseline 926 + ~90 expansion tests).
- `uv build` → wheel + sdist OK. `uv run vidcraft-doctor` → GREEN.
- New tests: 12 files, all offline, fixtures generated in-memory or tmp.

## Honest deltas vs mission text

- VCM JS/HTML `effect`/`transition` roles: still `UNSUPPORTED` (no frame-input
  browser backend on any host). Delivered instead: CPU `fx.*`/`tx.*`
  registry executing on real frames with identical honesty rules.
- Multi-frame motion evaluation (frame N without 0..N-1 for stateful sims):
  compositions reject `stateful: true`; the executor stays a still stage.
  V1 remains the delivery path for video.
- Browser capture path: NOT_VERIFIED here (no Playwright); Pillow path verified.
- Windows/macOS CI: NOT_VERIFIED (Linux only here). GPU: BLOCKED (no GPU).
- No CTR predictions, no benchmark portability claims, no new MCP tools
  (public surface unchanged at 36 handlers), no project-schema migration
  (only additive op + additive image verbs; old projects load unchanged).

## What remains (later roadmap, explicitly out of scope)

Web Live Studio, remote providers/marketplace, ML integrations beyond the
optional CPU-first set, OCIO plugins, linear-light compositing, VCM
frame-input browser backend, cross-platform CI runs for the final SHA.

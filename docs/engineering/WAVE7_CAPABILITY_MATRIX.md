# WAVE 7 capability matrix — evidence-based, 2026-12-03

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Base: `238539f`. "tested" = test in `tests/` exercises it on Linux
(Python 3.14, ffmpeg 8.0.1, Playwright 1.65.2 + Chromium, bwrap uid 994).
"needs platform run" = code + tests exist, only Linux executed here.

## Render core

| Capability | Status | Evidence |
|---|---|---|
| V1 production renderer (default export path) | tested | `mcp/tools/common.py:232` calls `ffmpeg_backend.render_project`; no MCP/CLI caller uses V2 for delivery |
| V1/V2 rational source time mapping | tested | V2 `executor_v2_video.py:544-623` exact int math; V1 `_stamped_src_rate`; timemap golden tests + VFR e2e |
| V2 plan→slice bridge (cuts, xfade, constant speed, gain, static image overlays) | tested | `render/plan_to_slice.py`; 6 v1-vs-v2 differentials in `test_wave7_plan_to_slice.py` |
| V2 missing: multi-track, curves, complex transitions, ducking, loudness, motion, masks, video blend modes, VCM browser render, captions, grades, HDR | honest `UNSUPPORTED` | slice + adapter gates; every refusal names the node |
| Storyboard preview reuse (any delivery profile) | tested | `find_existing_preview`; `test_wave7_storyboard` |
| Segment cache (V1, content-signature) | tested | `.sig.json` + invalidation tests |
| VFR per-frame PTS table in probe | missing (documented) | `media/probe.py:59`; `domain/timemap.py` supports explicit tables |
| HDR/10-bit delivery (V1) | tested (V1 only) | `_apply_tonemap`, `_hdr_delivery` yuv420p10le |

## VCM hybrid

| Capability | Status | Evidence |
|---|---|---|
| VCM generator / overlay / media-slot roles (H1/H2) | tested | Wave 5/6 suites + `test_wave6_mcp_proof.py` |
| VCM frame-input effects/transitions with manual A/B bindings | tested | `tests/test_wave6_fx_roles.py` (26 tests), straight-RGBA only, premult refused |
| Timeline-connected VCM transitions (neighbor auto-bind) | tested (Linux, real Chromium) | `test_wave7_vcm_neighbor.py`: overlay marker covering one silent overlap; side trims + post-fold clock; production v1 export verified |
| Audible/styled sides, shared-clip overlaps, multiple overlaps per marker | refused with typed reasons | `_check_neighbor_sides`, `_refuse_audible_sides`, `_find_neighbor_transition` ambiguity |
| Opacity/mattes/feather/blend modes (CPU compositor) | tested | `videoslot.py`, `compositing.py` |
| Reusable HTML effect pack (rgb-split/pixelate/glow as VCM modules) | missing | only CPU `fx.*`/`tx.*`; kinetic type + TSX components exist |

## MCP product surface (36 tools)

| Capability | Status | Evidence |
|---|---|---|
| Project/edit/render/QA/media workflows | tested | `tests/test_wave6_mcp_proof.py` footage + VCM flows, xfade-fold regression |
| Thumbnail MCP workflow (compile/render/preview/package, variants, manifest) | tested | `thumbnail` tool; `tests/test_wave7_thumbnail_mcp.py` (7 tests incl. real Chromium + Vietnamese glyphs) |
| Brief → EDL → patch → preview → QA → export director contract | missing | zero `brief/EDL` hits in src; workflow skill prose-only (advisory contract not shipped this wave) |
| 8 Agent Skills vs current tool names/schemas | tested (current) | all names/schemas match; thumbnail + project-workflow recipes updated to the `thumbnail` tool |
| `render_compile` | dry-run only by design | `tools/render.py` (`dry_run=false` → UNSUPPORTED) |

## Cross-platform / release

| Capability | Status | Evidence |
|---|---|---|
| Linux CI + full suite | tested | run `47244157252` green; local full suite 1174 passed / 3 skipped |
| Windows CI | verified then gated | run `47144130640` green (4/4 jobs); temporarily disabled 2026-12-04 (Linux-first) |
| Windows/macOS sandbox, GUI, Live Studio, marketplace, remote providers, ML extras | out of scope / optional | per mission §1; `settings_capabilities` reports honestly |
| `docs/STATUS.md` accuracy | refreshed | 2026-12-04 rewrite; stale "no v2 executor" claim removed |

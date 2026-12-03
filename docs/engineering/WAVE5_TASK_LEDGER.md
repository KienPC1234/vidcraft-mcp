# WAVE 5 task ledger — real HTML production, hybrid VCM, RenderIR v2

Base HEAD: `933bcf2f7c548039ba532eba1c9b730cd507cdfc` (master, 2026-12-02).
Working branch: `feat/wave5-phase0-ci-green` (scoped, no push without order).
Probe (this host): playwright 1.65.3 + managed chromium-1255 + bwrap → GREEN.
Toolchain: node v24.21.0, esbuild 0.21.0, tailwindcss v4.3.5, ffmpeg /usr/bin.

## Phase 0 — verified gap matrix (2026-12-03, evidence-backed)

| Area | Verdict | Evidence |
|---|---|---|
| Pillow thumbnail engine + 7 templates + tokens | VERIFIED (local Linux) | full suite exit 0, 997 collected |
| BrowserExecutor (managed Chromium) | VERIFIED (local) | `test_browser_executor.py` 12 passed, real Chromium |
| VCM overlay path H1/H2 (`codevideo_render.py`) | IMPLEMENTED, tests green local | suite exit 0; Windows CI skips browser tests (probe red) |
| Composition models + flatten + TSX components | IMPLEMENTED | `test_expansion_composition.py` green |
| CPU `fx.*`/`tx.*`, compositing, frame ports | IMPLEMENTED | `test_expansion_ports_fx.py` green |
| VCM `effect`/`transition` roles | NOT_VERIFIED (honest `UNSUPPORTED`) | `ROLE_EXECUTORS` maps to None; Phase 4 work |
| `render_composition_frame` scene runtime | NOT_IMPLEMENTED | no such API; Phase 2 work |
| RenderIR v2 video execution | NOT_IMPLEMENTED (still-stage only) | `executor_v2.py`; Phase 5 work |
| Browser thumbnail entrypoint | NOT_IMPLEMENTED | no module; Phase 1 work |
| Windows CI on `933bcf2` | FAILING (2 Wave-4 regressions) | `test_expansion_bench` (`resource` import), `test_resolve_font_stack_here` (Linux-only font dirs) |
| macOS CI / GPU | NOT_VERIFIED / BLOCKED | no such hosts here |

Local gates on HEAD: `ruff` pass, `mypy` pass (130 files), `pytest` exit 0 /
0 FAILED (997 collected, 3 pre-existing env skips), `vidcraft-doctor` GREEN.

## Task list

| ID | Phase | Owner | Branch/worktree | Files | Test evidence | Reviewer | Status | Blockers |
|---|---|---|---|---|---|---|---|---|
| W5-00 | 0 | lead | `feat/wave5-phase0-ci-green` | `bench/bench_expansion.py` (`_rss_mb` portable), `render/design_tokens.py` (`_font_search_dirs`), `test_expansion_design_tokens.py` (x-platform stack) | bench + tokens tests green local; CI re-run pending (no push per policy) | — | IMPLEMENTED | CI re-run needs push authorization |
| W5-01 | 1 | lead | `feat/wave5-phase0-ci-green` (same slice) | `render/browser_thumbnail.py` (new), `tests/test_wave5_thumbnail_browser.py` (new) | 4 passed real Chromium: PNG/JPEG/WebP, frame selection, headline isolation, device_scale, byte-identical re-render | — | VERIFIED (local Linux) | CI re-run needs push authorization |
| W5-02 | 2 | lead | `feat/wave5-phase0-ci-green` (same slice) | `render/scene_runtime.py` (new), `tests/test_wave5_scene_runtime.py` (new) | 5 passed real Chromium: 3-scene O(1) random access, frame-driven motion, slot footage, cache+invalidation, SCHEMA/UNSUPPORTED | — | VERIFIED (local Linux) | CI re-run needs push authorization |
| W5-03 | 3 | worker-A (ses_dc6c2b1f7ffe79mx8Wyw5N5ks1) | same checkout, owns ONLY `tests/test_wave5_hybrid_export.py` (test-only slice, no src/ changes) | pending | — | IN_PROGRESS | — |
| W5-04 | 4 | worker-B (done, architect-verified) | same checkout, owned ONLY `render/vcm_frame_fx.py` + `tests/test_wave5_frame_fx.py` (ROLE_EXECUTORS frozen) | 10 passed, architect re-ran green (24 w/ ports_fx); custom Canvas effect + wipe on real frames, endpoints, determinism, cache, typed rejections; explicit cpu_fallback only | — | VERIFIED (local Linux) | CI re-run needs push authorization; B's transient mypy complaint was a mid-write race with worker-C (current `mypy src` green, 134 files) |
| W5-04b | 4 | architect (tx.wipe endpoint inversion found by worker-B, confirmed empirically) | `render/code_effects.py` (`_wipe_mask` + endpoint clamp) + `tests/test_expansion_ports_fx.py` (corrected to contract) | verified all 4 directions exact at 0/1; no parity test pinned the old behavior; v1 ffmpeg wipe path untouched | — | VERIFIED (local Linux) | — |
| W5-05 | 5 | worker-C (done, architect-verified) | same checkout, owns ONLY `render/executor_v2_video.py` + `tests/test_wave5_v2video.py` (v1 path untouched) | 22 passed, architect re-ran green; scheduler 24/25/30+30000/1001, decode, audio-sync (<0.15s), VCM ingest real-Chromium, cache/cancel, V1 differential, parity matrix asserted | — | VERIFIED slice (local Linux); PARTIALLY_VERIFIED: VFR-file remap, partial windows, audio fx (led pointer in module) | CI re-run needs push authorization |
| W5-06 | 6 | — | — | `skills/*` updates only | — | — | NOT_VERIFIED | phases 1–5 (nothing to document yet) |
| W5-07 | 7 | — | — | 3 production demos | — | — | NOT_VERIFIED | W5-01..W5-05 |

Subagents: NOT used this session — shared renderer files (`render/*`) need
exclusive ownership; sequential execution reported per mission protocol.

## Continuation

1. Finish W5-01 on this branch: module + real-Chromium test green, then
   `ruff`/`mypy`/related `pytest`.
2. Re-run FULL `pytest -q` (browser tests now execute, slower).
3. Commit checkpoint on this branch only when W5-01 gate is green.
4. NO push / NO merge without explicit user order (mission §Phase 7 + policy).
5. Next session: W5-03 hybrid production path on a new scoped branch
   (W5-00/01/02 committed as `0f86282` + pending W5-02 checkpoint).

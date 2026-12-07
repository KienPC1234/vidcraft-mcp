# WAVE 7 task ledger — Public Beta Candidate

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

> **Status (2026-12-04):** this file is the historical execution log. The
> work was squash-merged at `723c03a` (follow-ups `f7a5493`, `b96a03d`,
> `32e7925`, `0394ae7`, `f428923`). For the final state read the "Task board
> status (final)" table below plus `WAVE7_RELEASE_GATES.md`; earlier sections
> keep the order things were discovered and fixed.

Base SHA: `238539f5c5dd199dfeb94f08581efa9133671838` (master, PR #7 Wave 6).
Branch policy: scoped branches only, never commit to master, never push/merge
without authorization (AGENTS.md + docs/COMMIT_POLICY.md).
Worktrees: /tmp/opencode/wt-* for coding agents; exclusive file ownership.

## Baseline (Wave 7A, in progress — architect, main checkout)

| Check | Result |
|---|---|
| `git rev-parse HEAD` | `238539f` matches mission brief |
| `uv sync --frozen --extra dev` + `ruff check src tests` | PASS (note: `dev` extra drops playwright; browser tests need `--extra codevideo-render`, playwright 1.65.2 + Chromium present) |
| `uv run mypy src` | PASS, 135 files, 0 issues |
| `uv build` | PASS (wheel + sdist) |
| `uv run vidcraft-doctor` | GREEN (ffmpeg 8.0.1 libass, node/esbuild/tailwind, bwrap uid 994) |
| `uv run pytest -q` (full) | 1134 passed, 3 skipped, 0 failed (dot-counted from `/tmp/opencode/pytest_wave7a.log`; run includes W7-04 fix + 2 new tests; final `-v` confirmation pending at release gate) |
| CI run 47039627628 | TO VERIFY (read off GitHub, not assumed) |

## Known-gap classification (mission §2)

> Snapshot from the audit at the start of Wave 7. Outcomes are recorded in
> "Task board status (final)" and the batch sections below.

| # | Suspected gap | Verdict | Evidence |
|---|---|---|---|
| 1 | RenderIR v2 not default export path | PENDING (W7-A audit) | — |
| 2 | V2 lacks speed/ducking/loudness/transitions/masks/HDR parity | PENDING (W7-A audit) | — |
| 3 | VCM transitions don't consume neighboring clips | PENDING (W7-B audit) | — |
| 4 | VCM alpha-overlay clip restrictions | PENDING (W7-B audit) | — |
| 5 | HTML thumbnail MCP workflow missing | CONFIRMED_GAP | W7-C audit: no thumbnail tool; only Python APIs (`render/thumbnail.py`, `render/browser_thumbnail.py`); skill is honest about it |
| 6 | VFR exact PTS integration | CONFIRMED_GAP (documented) | `media/probe.py:59` — per-frame PTS tables intentionally out of probe; `domain/timemap.py` supports explicit tables |
| 7 | Browser Skill evals incomplete on some hosts | PENDING (pytest result) | — |
| 8 | `render_storyboard` misses non-default-delivery previews | CONFIRMED_BUG (W7-04) | `mcp/tools/render.py:90` fixed name vs `mcp/tools/common.py:137-139` tagged name |
| 9 | `docs/STATUS.md` stale claims | CONFIRMED (W7-C + architect) | STATUS says "no v2 executor" but Wave 6 added `executor_v2_video.py` slice; says parity harness "tests only (no v2 executor)" — outdated |
| 10 | Autonomous Video Director not verified E2E | CONFIRMED_GAP | W7-C audit: zero `brief/EDL` hits in src; no Brief/EDL schema; workflow skill prose-only |

## W7-C MCP audit (completed, read-only)

- 36 MCP tools inventoried (`mcp/server.py`); contracts in `mcp/contracts.py:1-241`.
- All 8 skills reference current tool names/schemas — no staleness; two prose drifts noted (motion-design rule 5 vs frame-fx path; project-workflow "3 variants" aspirational).
- Top MCP gaps: `thumbnail_compile` (dry-run validate), `thumbnail_render` (Pillow),
  `thumbnail_preview` (browser, NEEDS_EXTRA-gated), `project_maintain(thumbnail_package)`,
  `edit_plan` advisory brief→shot-plan (no new renderer, honors AGENTS.md rule 11).

## Task board status (final, 2026-12-04)

| ID | Task | Pri | Final status |
|---|---|---|---|
| W7-01 | Baseline audit + capability matrix | P0 | VERIFIED (matrix + host probes) |
| W7-02 | Fix confirmed release blockers | P0 | VERIFIED (storyboard cache bug + CI test defects) |
| W7-03 | VFR PTS integration verification | P1 | PARTIAL — documented gap (average rate in probe; explicit tables in `timemap`) |
| W7-04 | Preview/storyboard cache correctness | P1 | VERIFIED (`find_existing_preview`, 2 tests) |
| W7-05 | V2 audio ducking | P1 | NOT_IMPLEMENTED — v1-only, explicit `UNSUPPORTED` |
| W7-06 | V2 loudness | P1 | NOT_IMPLEMENTED — v1-only, explicit `UNSUPPORTED` |
| W7-07 | V2 speed curves | P1 | NOT_IMPLEMENTED — constant rational speed only |
| W7-08 | V2 complex transitions | P1 | PARTIAL — native crossfade bridged; wipes/dips stay v1 |
| W7-09 | V2 masks + blend modes | P1 | NOT_IMPLEMENTED in v2 (v1 tested) |
| W7-10 | V2 VCM execution integration | P1 | NOT_IMPLEMENTED — v2 has no browser stage; v1 hybrid executes |
| W7-11 | V1/V2 differential harness expansion | P0 | VERIFIED (6 v1-vs-adapter differentials + refusals) |
| W7-12 | VCM neighboring-clip transition bindings | P1 | VERIFIED (silent sides, single fold; audible/styled refused) |
| W7-13 | VCM alpha + premultiplication | P1 | NOT_IMPLEMENTED — premultiplied refused |
| W7-14 | VCM clip transform + motion support | P1 | PARTIAL — compositor transforms/motion exist; H3 clip styling refused |
| W7-15 | VCM partial-window execution | P1 | PARTIAL — static image overlay windows; clip speed/effects still v1 |
| W7-16 | VCM source trim + time remapping | P1 | VERIFIED for H3 inputs (`src_in`); `local_offset_frames` still refused |
| W7-17 | HTML thumbnail MCP workflow | P1 | VERIFIED (compile/render/preview, 9 tests) |
| W7-18 | Thumbnail variant + packaging workflow | P2 | VERIFIED (1–8 variants + manifest) |
| W7-19 | Advanced typography components | P2 | NOT_IMPLEMENTED — kinetic title + TSX components exist from Wave 6 |
| W7-20 | Track mattes + animated masks | P1 | PARTIAL — v1 mattes tested; v2 refuses masks |
| W7-21 | Advanced image adjustment stack | P2 | NOT_IMPLEMENTED (image verbs from Wave 4 exist) |
| W7-22 | Reusable motion component library | P2 | NOT_IMPLEMENTED — TSX components + kinetic helpers exist |
| W7-23 | Video Director brief/EDL contracts | P1 | NOT_IMPLEMENTED (advisory schema not shipped) |
| W7-24 | Video Director execution recipe | P1 | NOT_IMPLEMENTED |
| W7-25 | Agent Skill real workflow evaluations | P1 | VERIFIED (8 skills, real MCP + Chromium) |
| W7-26 | E2E product advertisement | P0 | PARTIAL — hybrid VCM export proof, not a 30–45 s ad |
| W7-27 | E2E educational code video | P1 | NOT_IMPLEMENTED |
| W7-28 | E2E social video | P1 | NOT_IMPLEMENTED |
| W7-29 | E2E HTML thumbnail | P0 | VERIFIED (1280×720, Vietnamese, 3 variants) |
| W7-30 | Security + performance verification | P0 | PARTIAL — security reviewed; benchmarks not measured this wave |
| W7-31 | Cross-platform release verification | P0 | VERIFIED then gated — Linux+Windows green on `f7a5493`; Windows temporarily disabled |
| W7-32 | Documentation + beta readiness report | P0 | VERIFIED (STATUS/matrix/parity/gates/history, docs pruned) |

## Batch 2 — V2 promotion bridges (W7-05..W7-11, DONE 2026-12-03)

Branch: `feat/wave7-v2bridge` (from `feat/wave7-w704-storyboard`).
NOTE: worktree was found switched to `docs/wave6-closeout` (HEAD
`2152c54`, an external docs commit) mid-batch; all Batch 1 commits
intact in repo, Batch 2 worktree changes intact. Recovered with
`git checkout feat/wave7-v2bridge`. No push/merge performed by this agent.

| Change | Files | Status |
|---|---|---|
| Slice temporal overlay windows + RENDERER_VERSION /3 + cache key | `render/executor_v2_video.py` | VERIFIED (18 wave6 slice tests green) |
| Lowering: src_rate params, blend placement facts, conditional blocks (xfade/speed/static-overlay), bed markers + full-plan blend for static placements | `render/lowering.py` | VERIFIED |
| New plan→slice adapter (proven-exact subset, refuses rest) | `render/plan_to_slice.py` (new) | VERIFIED |
| Harness updates (2 transition tests → new rule + wipe/over-handle pins; actuator test allows bridge module with delivery-surface ban) | `test_render_parity.py`, `test_wave2_parity.py` | VERIFIED |
| Adapter tests: 12 units/refusals + 6 differentials | `test_wave7_plan_to_slice.py` (new) | VERIFIED (55/55 in batch scope) |

Design corrections during implementation (recorded honestly):
- Pre-shrinking sources / shifting src_in was WRONG: the slice `_frame_plan`
  already implements the v1 overlap model on full windows. Adapter passes
  full durations + transitions and lets the slice shrink.
- Overlay windows remap through shrinks with the post-shrink clock
  (`shrink_before` counts overlaps with `start + d <= plan_frame`).
- Audio under transitions refused (v1 clock semantics unmodeled); image
  beds drop exactly via `overlay_bed` markers (never id-guessed).
- Partial-overlay blends truncated the base chain (frames outside the
  window dropped): fixed in lowering — static placements now stack a
  FULL-plan blend over the intact chain, the over node keeps its window.
- Grade bridge DROPPED: v1 additive eq (+51 at brightness 0.2) vs slice
  still-stage tonemap (x1.2, +19) differ at DSP level. Mapping would need
  per-effect proof; all grades stay v1. Documented in adapter docstring.
- Still-speed accepted+ignored with differential proof (v1 no-op parity);
  speed_curve on stills still refuses (claims animation).

Task rows W7-05..W7-11, W7-15: partial — cuts/xfade/constant-speed/gain/
static-image-overlay bridged with differentials; duck/loudness/curves/
complex-transitions/masks/blends/VCM-render/HDR stay honestly UNSUPPORTED
(slice + adapter gates, never faked).

## Batch 3 — thumbnail MCP workflow (W7-17/W7-18, IN PROGRESS)

Branch: `feat/wave7-thumbnail` (from `feat/wave7-v2bridge`).

| Change | Files | Status |
|---|---|---|
| `ThumbnailIn` contract (compile/render/preview/package) | `mcp/contracts.py` | IMPLEMENTED |
| Thumbnail tool impls + dispatcher (branching out of handler per arch rules) | `mcp/tools/thumbnail.py` (new) | IMPLEMENTED |
| Tool registration | `mcp/server.py` (+1 tool = 37) | IMPLEMENTED |
| Tool count pin 36→37 | `test_wave2_parity.py` | IMPLEMENTED |
| README render line | `README.md` | IMPLEMENTED |
| MCP tests (Pillow + browser + variants + errors) | `test_wave7_thumbnail_mcp.py` (new) | VERIFIED (7/7 via MCP surface) |
| Skill accuracy (thumbnail + project-workflow recipes) | `skills/vidcraft-html-thumbnail/`, `skills/vidcraft-project-workflow/` | UPDATED to the `thumbnail` tool |
| README render line | `README.md` | UPDATED |

Gate D: external agent can now create/compile/preview/revise/export
thumbnails via MCP only (Pillow + browser paths, variants + manifest).
Demo 3 (1280x720 YouTube thumbnail, real footage, Vietnamese headline,
Tailwind + SVG + gradient, 3 editable variants) is covered by
`test_preview_browser_html_with_footage` + `test_package_browser_variants`.

## Batch 4 — VCM neighbor transitions (W7-12, IN PROGRESS)

Branch: `feat/wave7-vcm-neighbor` (from `feat/wave7-thumbnail`).

| Change | Files | Status |
|---|---|---|
| Neighbor auto-bind (match/validate/decode/surgery), FX_RENDERER_VERSION /2 | `render/codevideo_render.py` | IMPLEMENTED |
| Capability text (auto-bind replaces follow-up) | same | IMPLEMENTED |
| Wave6 contract test updates (capability reason, side-rejection wording) | `test_wave6_fx_roles.py` | IMPLEMENTED |
| Units + browser E2E (structure + production export) | `test_wave7_vcm_neighbor.py` (new) | VERIFIED (11/11; real Chromium + v1 export pixels) |
| Observed v1 splice rounding | test allows 50/51 frames, pins duration | documented, not weakened (duration + pixels still exact) |

Gate C evidence: overlay marker → left tail + right head decoded on the
host → module blends → sides trimmed with the v1 post-fold clock →
transition removed → production `render_project` emits red→blend→blue
with correct duration (1.667 s ±0.12). Audible sides refused (silent H3
output would drop the side mix); styled sides refused; shared-clip and
multi-match overlaps refused.

## Independent review (2026-12-03) — verdict REQUEST_CHANGES → fixes

Reviewer ran the new suites (real ffmpeg + managed Chromium) and found
2 blockers + majors. Fixes applied in this wave:

| Finding | Fix | Evidence |
|---|---|---|
| BLOCKER: H3 cache ignored neighbor side windows (slip edit served stale pixels) | `neighbor_tag` now hashes start/duration/src_in/src_out of both sides | `test_slip_edit_invalidates_neighbor_cache` (rendered again, keys differ, same window hits) |
| BLOCKER: partial `adjustment` off the encode chain was silently dropped | adapter refuses every `adjustment`/`caption`/`code_*`/`duck`/`loudness` node anywhere in the plan | `test_refusal_features_are_specific` asserts feature + node id |
| MAJOR: adapter consumed `crossfade`/`tx.crossfade` aliases v1 never folds | `_ADAPTER_XFADE_IDS = {"transition.crossfade"}` (subset of slice family) | `test_adapter_ids_match_slice` |
| MAJOR: audio `src_in` used stamped rate (diverges from v1 on non-30 fps) | `_map_audio` converts with the project rate like the v1 compiler | `test_audio_src_in_uses_project_rate_like_v1` (25 fps, src_in=30 → 1.2 s) |
| MAJOR: two neighbor folds refused with a misleading reason | prepare passes the live prepared project to `_prepare_frame_fx`, so later markers resolve on the shifted clock | `test_two_disjoint_folds_compose` (2 renders, gapless 130 frames, m2 at 90) |
| MAJOR: audible sides guard untested / rationale inaccurate | kept the guard (silent H3 output would leave a hole), now tested with a real AV side | `test_audible_side_refuses` |
| MAJOR: negative tests masked by `unknown-source` | feature-specific refusals with real assets | `test_refusal_features_are_specific` |
| MAJOR: E2E mid frame under-asserted | exported frame 25 compared to the module's own blended frame | `test_neighbor_transition_end_to_end` |
| MAJOR: `thumbnail` ignored width/height on Pillow | tool dims override the spec canvas (documented contract) | `test_pillow_render_honors_tool_canvas` (1920×1080) |
| MAJOR: browser package omitted `author.css` | package writes it beside the staged source | `test_package_browser_variants` checks dir contents |
| MINOR: overlay end one frame short (v1 inclusive) | adapter extends the half-open window by one frame | `test_overlay_window_matches_v1_inclusive_end` (20, 41) |
| MINOR: font_stack accepted host paths via MCP | `POLICY` for path-like faces | `test_pillow_rejects_host_font_paths` |
| MINOR: matcher allowed non-first video tracks | matcher restricted to the first video track | code + existing refusal tests |
| MINOR: `src_rate` 0 fallback | `or fps_num` fallback both places | code |

Accepted and documented, not fixed this wave:
- v1 renders crossfade interiors as pure A for stills (trimmed tail + full
  offset); the adapter blends honestly. Differentials sample outside the
  overlap; endpoints agree. Documented in `WAVE7_PARITY_REPORT.md`.
- Neighbor fold re-times overlays/audio after the cut with the v1
  post-shrink rule; clips intersecting the consumed B-head are refused
  rather than guessed. An overlay ending exactly at the cut remains a v1
  quirk, not modelled (refusal covers intersections).
- Pixel-parity of the adapter vs v1 is sampled, not exhaustive.

## Final delivery (2026-12-03)

Status: squash-merged to `master` and pushed on direct user order.

- Baseline: `238539f5c5dd199dfeb94f08581efa9133671838`
- Master commit (squash of 10 local commits): `723c03a59ec2dfd4ab36bf648c7d375a0b84e3f4`
- Push: `238539f..723c03a master -> master`
- CI run for the squash SHA `723c03a`: `47141676675` — FAILED (two test
  defects: a browser-dependent neighbor test missing its skip marker, and
  a DejaVu-only font expectation on Windows CI).
- Fix commit `f7a5493` (skip marker + platform font fallback at the MCP
  boundary); CI run `47144130640` — **SUCCESS on all four jobs**
  (ubuntu 3.11/3.12, windows 3.11/3.12).
- Final master after cleanup/merge (2026-12-04):
  `92a4d8c` — includes the Wave 7 squash `723c03a`, the CI fix
  `f7a5493`, the green-CI record `b96a03d`, the temporary Linux-only
  matrix `32e7925`, and the merged Wave 6 docs closeout.
- CI: green on all four jobs at `f7a5493` (run `47144130640`); Windows is
  temporarily disabled by user order from `32e7925` onward (Linux first).
  Re-enable by adding `windows-latest` back to the matrix.
- Merged feature branches deleted locally per COMMIT_POLICY §4.

Branch history before the squash (all local, now collapsed):
- `33e4070` feat(wave7): storyboard reuses delivery-tagged previews (W7-04)
- `0d3b355` docs(wave7): record Gate A baseline counts
- `be3d138` feat(wave7): RenderIR v2 plan-to-slice execution bridge (W7-05..W7-11)
- `87ebc4c` feat(wave7): first-class HTML thumbnail MCP workflow (W7-17/W7-18)
- `4005ccb` feat(wave7): neighbor-consumed VCM timeline transitions (W7-12)
- `34c6026`, `023a1bc`, `87b327c`, `5384947`, `50791cd` fixes/docs/review

Verification at the merged tree: `ruff check src tests` clean;
`mypy src` clean (137 files); `pytest` 1174 passed, 3 skipped, 0 failed
(1177 collected; Linux, ffmpeg 8.0.1, Playwright 1.65.2 managed Chromium);
`uv build` sdist+wheel and `vidcraft-doctor` GREEN.

Not implemented this wave (honest, no placeholders):
W7-13/14/16 (VCM alpha premultiplication, transform-motion, source trim
beyond H3 gates) — existing gates stay; W7-19/W7-21/W7-22 (typography
library, image adjustment stack, motion component library); W7-23/24
(brief/EDL director contract); W7-26..W7-31 E2E demos beyond the VCM
hybrid export; performance benchmark breadth; Windows CI read-out.

## Next exact action

1. Read the Windows/Linux CI result for the final SHA on GitHub (CI is
   the only cross-platform evidence; nothing here was run on Windows).
2. Merge `feat/wave7-integration` via PR (`git merge --squash` per
   docs/COMMIT_POLICY.md) once the user authorizes.
3. Next engineering priorities (in order): V2 ducking/loudness stages,
   V2 caption burn, `edit_plan` brief/EDL advisory contract, typography
   component library, benchmark breadth (warm/cold, 1080p matrix).

# WAVE 6 ledger — production integration

Base HEAD: `75fdbf35751972172619c04c60ac4f740e06ceba` (master, PR #5).
Working branch: `feat/wave6-phase0-release-blockers` (scoped, no push without order).

## Phase 0 — release blockers (architect, this session)

| ID | Issue | Evidence | Fix | Test | Status |
|---|---|---|---|---|---|
| W6-00a | Windows `GetProcessMemoryInfo failed` (`test_expansion_bench`) | CI log `3_test (windows-latest, 3.12).txt`: bare untyped ctypes call returned 0; only Windows FAILED test on `75fdbf3` | `bench_expansion._peak_rss_mb()`: psapi → K32 alias with explicit argtypes/restype → `tasklist` current-RSS fallback, honestly labeled via new `rss_source` field | `test_expansion_bench` asserts source ∈ {resource, psapi, k32, tasklist-current}; full Windows CI re-run pending push | IMPLEMENTED, CI re-run pending |
| W6-00b | Windows concurrent JSON-write WinError 5 warnings | CI log: 8× `store.py:356 _replace_atomic` PermissionError; writer threads died silently (traceback to stderr), test tolerated lost writes | retry budget 20→200 tries, capped backoff (~19 s worst case; multi-second AV/indexer holds observed: 11/200 writes exceeded the 5 s budget on 75fdbf3 follow-up run); test now collects writer exceptions and asserts none | `test_concurrent_write_json_never_torn` strengthened (fails on silent writer death); Windows CI re-run pending push | IMPLEMENTED, CI re-run pending |
| W6-00c | CLA workflow fails on every push (0 jobs) | 24/24 runs event=push/conclusion=failure/zero jobs (incl. run 24 evaluating the rewritten trigger); 0 correct-trigger runs despite PRs #4/#5; no check-runs produced; branch unprotected → zero merge impact; YAML valid; action ref `v2.5.2` exists | broken workflow file REMOVED (`CLA.md` + `signatures/cla.json` kept); trigger rewrite was empirically refuted as the cause | push-observation: phantom runs must stop when the file is gone; persistence proves stuck server-side registration (admin UI) | IMPLEMENTED, verification = this push |

Phantom-run mechanism (decisive experiment): the trigger rewrite did NOT
stop them — run 24 evaluated the rewritten `pull_request` file on a push
event and failed identically with zero jobs. Trigger content is therefore
irrelevant: this is a scheduler-side rejection of this workflow
registration, which never produced a single successful run or check-run.
Fix applied: the broken workflow file is REMOVED (`CLA.md` and
`signatures/cla.json` kept for clean re-adding later). Push-observation
decides: if phantom runs appear for a file that no longer exists, only the
admin UI (Settings → Actions) can clear the stuck registration. No
functional loss — the gate never enforced anything (zero PR runs ever,
branch unprotected, CLA proves nothing without a signatures flow).

## Later phases (Wave 6 mission §Phase 1–5)

| ID | Phase | Owner | Files | Status |
|---|---|---|---|---|
| W6-01 | MCP integration | architect (this session) | `tests/test_wave6_mcp_proof.py` (new, MCP surface only) | 2 passed: footage flow (create/ingest/patch/storyboard/export_images/export+poll/decodable 90-frame MP4) + VCM flow (build/validate/trust_request/out-of-band approve/preview PNG/add_vcm_clip/export); no direct service/backend calls | — | VERIFIED (local Linux; browser test ran real Chromium) | thumbnail-via-MCP: no such tool exists; `export_images` + `footage_storyboard` are the closest real capabilities (recorded, not faked) |
| W6-02 | Real VCM effects | — | role wiring → `vcm_frame_fx` (pointers in W5 ledger) | NOT_VERIFIED |
| W6-03 | RenderIR v2 parity | — | extend `executor_v2_video` slice | NOT_VERIFIED |
| W6-04 | Creative motion features | — | additive only, no heavy ML | NOT_VERIFIED |
| W6-05 | Agent evals vs MCP | — | workflow evaluations | NOT_VERIFIED |

Subagents (4 worktrees, exclusive ownership, HEAD 4e00d4d):

| Worker | Phase | Worktree / branch | Owns (exclusive) | Status |
|---|---|---|---|---|
| A | W6-02 fx roles | `/tmp/opencode/wt-02-fx-roles` / `feat/w6-02-fx-roles` → merged to `feat/wave6-integration` | `codevideo_render.py` (H3 integration), `vcm_frame_fx.py` (additive props), `tests/test_wave6_fx_roles.py` (26 tests) | 43 passed in worktree (real Chromium); architect + independent reviewer re-ran green in integration; 5 old-contract tests updated to the new advertised behavior | COMMITTED `043d6d3`, merged | VERIFIED (independent review, no findings) |
| B | W6-03 v2 parity | `/tmp/opencode/wt-03-v2-parity` / `feat/w6-03-v2-parity` → merged to `feat/wave6-integration` | `executor_v2_video.py`, `tests/test_wave6_v2parity.py` | 39 passed 1 skipped in worktree; architect + independent reviewer re-ran green in integration (0 skipped, browser tests real) | COMMITTED `bb02a58`, merged | VERIFIED (independent review, no findings) |
| F1 | W6-05 finding (D) → architect fix | `render/ffmpeg_backend.py` (`record` kwarg + applied fold), `mcp/tools/common.py` (expected duration), `tests/test_wave6_mcp_proof.py` (+regression test) | MCP transition export failed delivery (authored 90f vs folded 78f); fix passes exact applied fold via render record — no re-derivation | `test_mcp_export_with_transition_passes_delivery` green (78 frames exact); `test_eval_04_motion_design` updated to assert the fixed behavior | VERIFIED (local; CI on merge) |
| W6-02 | fx roles wired (worker-A) → architect integrated | `codevideo_render.py` (H3 branch, ROLE_EXECUTORS → frame-fx), `vcm_frame_fx.py` (props), `tests/test_wave6_fx_roles.py` (26 tests) | 5 old-contract assertions updated to the new advertised behavior; skill docs updated (vcm-contract.md + SKILL.md rules 1/2/7) | architect re-ran suites green; old tests corrected not weakened | VERIFIED (local; CI on merge) |
| C | W6-04 creative | `/tmp/opencode/wt-04-creative` / `feat/w6-04-creative` → merged to `feat/wave6-integration` | `render/motion_graphics.py` + `tests/test_wave6_creative.py` (new only) | 31 passed in worktree; browser test re-ran GREEN in main checkout + independent review (0 skipped) | COMMITTED `89c1443`, merged | VERIFIED (independent review, no findings) |
| D | W6-05 evals | `/tmp/opencode/wt-05-evals` / `feat/w6-05-evals` → merged to `feat/wave6-integration` | `docs/engineering/WAVE6_EVALS.md`, `tests/test_wave6_evals.py` (9 tests) | 9 passed in worktree; F1 finding fixed by architect (record dict), eval test + doc updated; independent reviewer re-ran green | COMMITTED `01aea64`, merged | VERIFIED (independent review, no findings) |

Integration (architect, after workers report): merge worktree branches →
review + full gates → PR → squash-merge to master. Independent reviewer
spawned after integration lands.

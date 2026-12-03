# WAVE 6 ledger — production integration

Base HEAD: `75fdbf35751972172619c04c60ac4f740e06ceba` (master, PR #5).
Working branch: `feat/wave6-phase0-release-blockers` (scoped, no push without order).

## Phase 0 — release blockers (architect, this session)

| ID | Issue | Evidence | Fix | Test | Status |
|---|---|---|---|---|---|
| W6-00a | Windows `GetProcessMemoryInfo failed` (`test_expansion_bench`) | CI log `3_test (windows-latest, 3.12).txt`: bare untyped ctypes call returned 0; only Windows FAILED test on `75fdbf3` | `bench_expansion._peak_rss_mb()`: psapi → K32 alias with explicit argtypes/restype → `tasklist` current-RSS fallback, honestly labeled via new `rss_source` field | `test_expansion_bench` asserts source ∈ {resource, psapi, k32, tasklist-current}; full Windows CI re-run pending push | IMPLEMENTED, CI re-run pending |
| W6-00b | Windows concurrent JSON-write WinError 5 warnings | CI log: 8× `store.py:356 _replace_atomic` PermissionError; writer threads died silently (traceback to stderr), test tolerated lost writes | retry budget 20→100 tries, capped backoff (~5 s worst case); test now collects writer exceptions and asserts none | `test_concurrent_write_json_never_torn` strengthened (fails on silent writer death); Windows CI re-run pending push | IMPLEMENTED, CI re-run pending |
| W6-00c | CLA workflow fails on every push (0 jobs) | 22/22 runs event=push/conclusion=failure/zero jobs; 0 `pull_request_target` runs despite PRs #4/#5; no check-runs produced; branch unprotected → zero merge impact; YAML valid; action ref `v2.5.2` exists | repo-side: `pull_request` trigger (safe: single maintainer, no forks), `signatures/cla.json` created (`[]`), doc URL `main`→`master`; scheduler mystery documented in-file | NOT verifiable locally — empirical test is the branch push itself (phantom push-runs must stop; PR run must execute) | IMPLEMENTED, verification = push + PR observation |

Phantom-run mechanism (best available evidence): the `pull_request_target`
form never fired correctly in this repo; cause is scheduler-side (no
check-runs, no jobs, valid YAML). If phantom failures persist after the
rewrite, the remaining lever is repo Settings → Actions (admin UI) —
recorded here, not guessed further.

## Later phases (Wave 6 mission §Phase 1–5)

| ID | Phase | Owner | Files | Status |
|---|---|---|---|---|
| W6-01 | MCP integration | architect (this session) | `tests/test_wave6_mcp_proof.py` (new, MCP surface only) | 2 passed: footage flow (create/ingest/patch/storyboard/export_images/export+poll/decodable 90-frame MP4) + VCM flow (build/validate/trust_request/out-of-band approve/preview PNG/add_vcm_clip/export); no direct service/backend calls | — | VERIFIED (local Linux; browser test ran real Chromium) | thumbnail-via-MCP: no such tool exists; `export_images` + `footage_storyboard` are the closest real capabilities (recorded, not faked) |
| W6-02 | Real VCM effects | — | role wiring → `vcm_frame_fx` (pointers in W5 ledger) | NOT_VERIFIED |
| W6-03 | RenderIR v2 parity | — | extend `executor_v2_video` slice | NOT_VERIFIED |
| W6-04 | Creative motion features | — | additive only, no heavy ML | NOT_VERIFIED |
| W6-05 | Agent evals vs MCP | — | workflow evaluations | NOT_VERIFIED |

Subagents: NOT used for Phase 0 (diagnostic + 3 small fixes, shared files).
Spawn ≤4 workers with non-overlapping ownership only after Phase 0 gates pass.

# Next actions — VidCraft (checkpoint 2026-12-04, supersedes the 2026-12-03 note below)

Current SHA: `b96a03d` (Wave 7 production completion squash `723c03a` plus
the two follow-up commits), pushed to `origin/master`. Worktree clean; the
`docs/wave6-closeout` branch is now squash-merged here and deleted.

## State
1. Wave 7 merged: storyboard preview reuse, RenderIR v2 plan→slice bridge
   (proven-exact subset, V1 stays delivery), neighbor-consumed VCM
   transitions, first-class `thumbnail` MCP tool, docs matrix/parity/gates.
2. CI: Linux + Windows were green on `f7a5493` (run `47144130640`).
   **Windows is temporarily disabled in `.github/workflows/ci.yml`**
   (user order 2026-12-04) while Linux is stabilised; re-enable by adding
   `windows-latest` back to the matrix `os` list.
3. Full Linux gate at the squashed tree: `ruff` clean, `mypy src` clean
   (137 files), `pytest` 1174 passed / 3 skipped, `uv build` +
   `vidcraft-doctor` green.

## Now
1. Keep the Linux-only CI green on every push.
2. Investigate the two Windows-only test defects fixed on `f7a5493`
   (browser-skip marker, DejaVu font expectation) with the Windows leg
   re-enabled in a throwaway branch, then restore the full matrix.
3. Next product priorities: V2 ducking + loudness + caption burn stages,
   `edit_plan` brief/EDL advisory contract, typography/matte component
   library, cold/warm 1080p benchmarks.

---
# Next actions — VidCraft repair (checkpoint 2026-12-03, supersedes 2026-12-02 note below)

Current SHA: `238539f` = PR #7 Wave 6 production integration (fx roles, v2 parity,
creative, evals), squash-merged to master and pushed to `origin/master`.
Branch: `docs/wave6-closeout-status` (scoped, docs only). Worktree clean.
Wave A fixes are in master via PRs #1–#2; Wave B1 commit journal via PR #2;
Wave 5 via PR #5; expansion via PR #4. The `fix/wave-a-ci` / `fix/wave-b-commit`
notes below are history — do not reopen those branches.

## Now
1. Full `pytest -q` on `238539f` — DONE Linux: **1134 passed, 4 skipped**.
   One transient: background run failed
   `test_vcm_media_slots.py::test_rebinding_invalidates_the_overlay_cache`
   (browser-probe `DomainError`); passes in isolation, in VCM subset, and in
   full re-run → recorded as flake, not a product bug. Re-open only if it
   fails twice on the same SHA.
2. `ruff`/`mypy` — DONE, green (135 files).
2. Check CI status for `238539f` on GitHub (4-job matrix); Wave 6 bulk-merged
   without a per-SHA Windows confirmation recorded here.
3. Commit this docs closeout on the scoped branch; merge via PR (squash).

---
# Next actions — VidCraft repair (checkpoint 2026-12-02)

Integration SHA: e4b4c0b (base) + uncommitted fix/wave-a-ci changes (see `git status`).
Branch: fix/wave-a-ci. Worktree: /data/vidcraft-mcp (clean at start, now dirty).

## Done in this execution
- Wave A fixes for toolchain hermetic, storage retry + canonical orphan,
  package canonical collisions + portable tests, sandbox Windows fallback,
  STT main.CPL trap, audio apad bed, VFR portable select, audio test diagnostics.
- Linux regression subset green; ruff green.
- Ledger at docs/engineering/REPAIR_LEDGER.md.

## Single next command
uv run mypy src 2>&1 | tail -5; uv run pytest -q 2>&1 | tail -8

## Then
1. `git add -A && git commit` (scoped: fix(wave-a): ...), record SHA in ledger.
2. Push branch and trigger CI; `gh run view <id> --job <jid> --log-failed`.
3. Fix remaining Windows failures (esp. wave2 600s hang) with Windows logs.
4. Wave B: storage UoW journal (see mission §4.B1) — do NOT wrap in try/except.

## Active file owners (Wave A, to avoid collisions)
- codevideo/runtime.py, worker/toolchain.py, worker/compiler.py, test_vcm_build.py — Lead
- storage/store.py, test_wave1_persist.py — Lead
- codevideo/package.py, test_vcm_package.py, test_sandbox.py — Lead
- media/stt test, render/ffmpeg_backend.py (apad), test_audio_bed.py, test_vfr_e2e.py — Lead
- test_wave2_backend.py hang — unowned, needs Windows runner

## Blockers
- No Windows runner locally; Windows verification requires CI.
- Do NOT push to master; use fix/wave-a-ci branch + PR.
- Do NOT run concurrent CPU-heavy FFmpeg suites against constrained runner.

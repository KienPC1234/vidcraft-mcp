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

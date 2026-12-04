# Next actions — VidCraft (checkpoint 2026-12-04, single current checkpoint)

Current SHA: `0394ae7` (Wave 7 plus cleanup/merge follow-ups), pushed to
`origin/master`. Worktree clean; only `master` remains (local + remote).

## State
1. Wave 7 merged: storyboard preview reuse, RenderIR v2 plan→slice bridge
   (proven-exact subset, V1 stays delivery), neighbor-consumed VCM
   transitions, first-class `thumbnail` MCP tool, docs matrix/parity/gates.
2. CI: Linux + Windows were green on `f7a5493` (run `47144130640`).
   **Windows is temporarily disabled in `.github/workflows/ci.yml`**
   (user order 2026-12-04) while Linux is stabilised; re-enable by adding
   `windows-latest` back to the matrix `os` list.
3. Full Linux gate at HEAD: `ruff` clean, `mypy src` clean (137 files),
   `pytest` 1174 passed / 3 skipped / 0 failed, `uv build` +
   `vidcraft-doctor` green. Linux CI green on `0394ae7` (run `47244157252`).

## Now
1. Keep the Linux-only CI green on every push.
2. Investigate the two Windows-only test defects fixed on `f7a5493`
   (browser-skip marker, DejaVu font expectation) with the Windows leg
   re-enabled in a throwaway branch, then restore the full matrix.
3. Next product priorities: V2 ducking + loudness + caption burn stages,
   `edit_plan` brief/EDL advisory contract, typography/matte component
   library, cold/warm 1080p benchmarks.

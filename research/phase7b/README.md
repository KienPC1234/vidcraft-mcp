# Phase 7B research scripts (isolated)

Research/evaluation helpers only — never imported by `vidcraft` production code,
not part of the default install or CI. They expect the Phase 7A evaluation tree
under `/data/phase7a-evaluation` (HyperFrames `0.10.81`, Playwright browser
build 1260, fixtures and workloads) and write evidence under
`/data/phase7b-evidence`.

- `hyperframes_experiment.py` — render a Phase 7A workload N times with one
  named configuration, compare decoded frames (framemd5) and per-frame
  RGB PSNR/SSIM.
- `aggregate_determinism.py` — aggregate the recorded repeatability groups
  into `determinism_summary.json` / `.csv`.

See `docs/engineering/PHASE7B_HYPERFRAMES_VALIDATION.md` for results and limits.

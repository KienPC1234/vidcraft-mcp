# Next actions — checkpoint 2026-12-04 (Wave 10 keyless assets)

## Wave 10 state (merged locally to `master`; not pushed)

- Keyless adapters: Wikimedia Commons, Internet Archive, Openverse.
- Offline tests: 11 (`test_wave10_keyless_providers.py`); full suite exit 0.
- Live keyless search verified for all three (Wikimedia/IA/Openverse).
- Live acquisition verified once (Wikimedia JPEG 379,331 B, ALLOWED).
- Openverse acquisition is limited to `upload.wikimedia.org` and
  `*.staticflickr.com`; other sources are discovery-only.
- SVG is searchable, not acquirable (raster pipeline).
- **No YouTube rip**; use local `asset_ingest` for owned/rights-cleared files.

## Wave 9 state (local master, not pushed)

- `feat/wave9-preview` (`635e360`) implements the project-frame evaluator,
  content-addressed frame cache, priority scheduler/sessions, loopback preview
  transport and opt-in strict preflight. Focused tests green; full suite run
  on the merged tree (see the final report for the count).
- `feat/wave9-assets` (`3b13efe` + `d4151e2`) implements Pexels/Pixabay
  search/resolve, license approval, SSRF-hardened acquisition, provenance
  ingest and the `asset_provider` MCP tool. 45 offline tests are green.
  **Live provider verification is NOT_VERIFIED**; no real key was used.
- `feat/wave9-integrate` was squash-merged into local `master`
  (`18b9b9c`); nothing was pushed. The feature branches/worktrees remain for
  audit.
- Demos: `bench/demo_wave9_preview.py` produced real frames + a real export at
  `/tmp/vidcraft-wave9-demo-b` (v1 fallback due to the caption; cache hits
  verified). VCM is not part of that demo.

## Next (priority order)

1. Exercise Pexels and Pixabay with real keys (Gates E/F); mocked contract
   tests do not count as live verification.
2. Wire provider candidates into the Director: requirements -> provider search
   -> approve -> acquire -> `edit_plan` compile -> dry-run patch. Keep all
   mutations inside `timeline_patch` (`dry_run`, `base_revision`,
   `request_id`).
3. Add a Level 2 before/after VCM preview E2E (trusted module + real
   Chromium) and a packaged client demo of the loopback transport.
4. VCM Wave 9 hybrid cases (audible transitions, alpha contracts,
   motion/masks, shared-clip chaining) remain typed refusals; implement one
   proven case per batch.
5. Re-run clean-wheel model inference; restore Windows CI only on explicit
   authorization, then macOS.
6. Public beta only after the above and independent review; no continuous
   playback claim without a real playback clock/audio/buffering implementation.

---

# Next actions — checkpoint 2026-12-04 (Wave 8 consolidated)

## State

- **master** was merged from `feat/wave8-consolidated` as squash commit
  `c0678a2` and pushed to `origin/master` on explicit user authorization
  (2026-12-04). Baseline was `14af989` (GTCRN speed curves). The review
  branch `feat/wave8-consolidated` (`76b811f`) is retained locally.
- The consolidated work carried:
  1. squash-integration of `feat/wave8-integrate` (`c20c9f7`, aggregating
     the reviewed xfade fix, V2 duck/loudness/static captions, director
     Brief→EDL + `edit_plan` tool, VCM styled sides, 1080p bench, docs);
  2. merge of `feat/wave8-streaming` (`f25f7cc`): streaming v2 render,
     pooled decoder, exact VFR PTS scan/cache/frame selection;
  3. Batch A correctness on top: `p=k/d` crossfade parity, chained V1
     folds, audio clock under folds, short-middle validation, content-hash
     cache identity + validated hits/concurrent staging, GTCRN blockwise
     inference + cache validation, atomic resource extraction, benchmarks
     and tests;
  4. documentation truth pass (`STATUS`, ledger, matrix, parity,
     benchmarks, gates, README, AUDIO_CLEAN).
- Previous agent worktrees stay at `/tmp/opencode/wt-wave8-*`; do not reuse
  their files as a source of truth over this branch.

## Gates (this Linux host)

- `ruff check src tests` clean, `mypy src` clean (141 files).
- Full `pytest` green (see the final report for the exact count); 5
  environment-gated skips, no failures.
- `uv build` produces sdist+wheel; the wheel contains
  `resources/models/gtcrn/gtcrn.onnx` + `rnnoise/voice.rnnn` + NOTICs;
  a clean venv install at `/` loads both and runs GTCRN inference.
- `vidcraft-doctor` GREEN. `.github/workflows/ci.yml` unchanged
  (Linux-only window; Windows still disabled by the recorded user order).

## Next (priority order)

1. **Audible VCM neighbour transitions** (W8-11): the H3 video output is
   opaque/silent. Design an independent audio path (resolve left/right
   source audio, shared timeline clock, overlap handling, no duplicated or
   dropped samples) before touching the renderer. Refuse until proven.
2. **Creative captions** (W8-10): frame-driven word highlighting / kinetic
   cards above the existing static ASS burn; keep Unicode, safe areas and
   editable timing. Karaoke/partial windows still refuse.
3. **Alpha/matte contracts** (W8-12/15): codify straight vs premultiplied,
   sRGB vs linear, RGBA output formats, and halo tests before advertising.
4. **Cache hardening beyond Batch A** (W8-05 remainder): `CacheStore.get`
   payload verification, manifest `manifest_key` omission, H1/H3 rate
   stamps, loudness-bed key, scene-frame integrity, embedding options.
5. **Piped GTCRN** decode→model→encode to remove the remaining O(window)
   decode array; listening tests on licensed real recordings.
6. **Production demos** (W8-28..32) on this branch: product ad, code
   explainer, social 9:16, hybrid effects, thumbnail suite, with QA.
7. **Windows restoration branch**: re-enable `windows-latest` in a throwaway
   branch, fix the two known platform-only test defects, run it; only then
   claim Windows support. macOS remains NOT_VERIFIED.
8. Public beta only after the above + independent review of the consolidated
   branch; microbenchmarks are same-host and never a cross-platform claim.

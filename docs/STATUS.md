# Status matrix — evidence-based, 2026-12-04 (Wave 10 keyless assets, local)

> **Wave 10 keyless asset providers (merged locally to `master`; not pushed):**
> Wikimedia Commons, Internet Archive and Openverse search/resolve/acquire
> adapters with no API keys; Pexels/Pixabay remain keyed. Openverse acquisition
> is limited to explicit Wikimedia/Flickr source hosts; SVG is searchable but
> not acquired; IA permits its own `*.archive.org` CDN suffix. Live keyless
> search verified for all three; one Wikimedia JPEG live acquisition verified.
> No YouTube rip. See `docs/engineering/WAVE10_KEYLESS_ASSETS.md`.
>
> **Wave 9G Director asset integration:** `director` (`plan_assets` /
> `acquire_assets`) + live keyless Demo A: Wikimedia search → 2 acquisitions →
> EDL → `timeline_patch` → 5 preview frames → strict QA → real 640x360/2.6 s
> MP4 (224,118 B). Full-range JPEG sources now deliver limited-range
> `yuv420p`. See `WAVE9_TASK_LEDGER.md`.
>
> **Wave 9 checkpoint (merged locally to `master` as a squash commit; not pushed).**
> `feat/wave9-preview` (`635e360`) adds a real project-frame evaluator: v2
> single-frame composition through the production per-frame compositor plus a
> content-addressed v1 reference fallback for captions/VCM/grades; a validated
> preview frame cache with content signatures (not revision-only); a bounded
> priority scheduler with latest-request-wins/coalescing/sessions; a loopback
> token-protected preview transport; and opt-in strict preflight
> (`render_export(strict=true)`) that turns named silent-loss warnings into
> recoverable blocks. New tests: 32 focused; parity vs real v1 export
> mean-abs ≤14. Bench (640x360): warm scrub 2.43 ms median, cold 21.96 ms
> median. Asset discovery/acquisition is implemented on a separate branch
> (`feat/wave9-assets`, merged locally): Pexels/Pixabay search/resolve, license
> policy, SSRF-hardened acquisition, provenance ingest and one `asset_provider`
> MCP tool. **Live provider verification is NOT_VERIFIED** (no real key run);
> offline contract/security/ingest tests are green. Continuous playback and
> VCM Wave 9 hybrid cases are **not** claimed.
>
> Wave 8 merged to master as squash commit `c0678a2` and pushed to
> `origin/master` (2026-12-04, explicit user authorization). Honest xfade
> `offset=0` inside the trimmed overlap windows +
> chained `A>B>C` folds; advisory Brief->Plan->EDL + thin `edit_plan` MCP tool
> (38 tools) + brief-from-SRT; v2 duck/loudness/static-caption stages (V1
> delivery preserved); VCM styled sides + sequential styled folds; 1080p
> bench reproducible.
>
> Batch A adds: streaming v2 video (O(1) retained frame memory, encoder
> backpressure, `RENDERER_VERSION /5`), pooled reusable source decoder
> (9.45× sequential decode), exact rational VFR PTS scan + content-addressed
> cache + prior-stamp frame selection, frame-by-frame V1/V2 crossfade parity
> (`p=k/d`), content-hash cache identity (V2 opt-in API + V1 segments) + validated hits, GTCRN blockwise
> inference (bit-exact, RTF ≈0.6), validated audio-clean cache, atomic
> resource extraction, and verified bundled models in a clean wheel.
>
> `lowering.PARITY` intentionally unpromoted (lowering still blocks by
> design). Everything below this line is earlier history, kept intact.

## Wave 7 history (2026-12-04, unchanged)

"Tested" = a test in `tests/` exercises it on this host (Linux, Python 3.14,
ffmpeg 8.0.1, Playwright 1.65.2 + Chromium, bwrap, uid 994).
"Needs platform run" = code + tests exist but only Linux was executed here.
"Missing" = no execution path yet; the tool refuses honestly.

CI: Linux (3.11/3.12) is the active gate and green on `0394ae7`. Windows was
green on `f7a5493` (run `47144130640`) and is temporarily disabled afterwards
(Linux-first, user order 2026-12-04) — re-enable before a public release.

## Closed this round (Wave 7)

| Area | Evidence | Status |
|---|---|---|
| Storyboard reuses delivery-tagged previews | `find_existing_preview` sidecar match; `test_wave7_storyboard` 2 tests | tested |
| RenderIR v2 plan→slice execution bridge | `render/plan_to_slice.py`; cuts/gaps/crossfade/constant-speed/gain/static image overlay; 6 v1-vs-v2 differentials + 12 units/refusals | tested |
| V2 slice temporal overlay windows | `SliceOverlay.start_frame/duration_frames`, `RENDERER_VERSION /3` | tested |
| Lowering conditional blocks (exact subset) | xfade with handles, rational speed, static integer image overlay; wipe/over-handle/curve/mask stay blocked | tested |
| Neighbor-consumed VCM transitions | `codevideo_render` auto-bind (overlay marker covering one overlap, silent sides), side trims + post-fold clock, transition removed; units + real-Chromium E2E incl. v1 export | tested (Linux) |
| First-class thumbnail MCP workflow | `thumbnail` tool: compile/render/preview/package; Pillow + Chromium; variants + manifest; 7 MCP-surface tests | tested (Linux) |
| 37-tool contract pin | `test_wave2_parity` tool set + handler purity | tested |
| Speech cleanup (`set_audio_clean`: RNNoise + GTCRN + spectral) | `tests/test_audio_clean.py`, `test_audio_clean_gtcrn.py`; `bench/bench_audio_clean.py` | tested (Linux) — GTCRN SI-SNR +7.98 dB vs RNNoise +5.00 dB (synthetic); stereo image + speed/curves covered |

## Still missing (honest)

| Area | What is missing | Why it is not advertised |
|---|---|---|
| RenderIR v2 delivery cutover | v1 still renders exports | adapter is opt-in (`render_plan_slice`), no MCP/CLI caller; parity subset only |
| V2 masks/motion/blend>normal/HDR/grades/VCM browser, karaoke/partial captions | explicit `UNSUPPORTED` in slice + adapter | each needs a new executor stage; duck/loudness/static captions now execute (`test_wave8_v2parity`) |
| VCM neighbor transitions | audible sides, styled sides, shared-clip overlaps, multiple overlaps per marker | refused with typed reasons; v1 native transition remains |
| VCM `local_offset_frames`, VCM clip speed/effects | refused in H3 | no module timeline / alpha-safe implementation |
| Windows/macOS sandbox + CI | code paths exist | only Linux executed here |
| VFR frame selection in v1 | v2 slice consumes exact PTS tables; v1 still average-seeks | `media.pts` scan/cache + `SliceSource.vfr_pts` are integrated in v2; v1 keeps its honest guard (`VFR_REMAP_UNSUPPORTED` for remaps) |
| GUI / Web Live Studio / marketplace / remote providers | optional | out of core release gate |
| Benchmarks | decode/streaming/GTCRN/1080p numbers on one host | no GPU/4K/cross-machine claims; see `WAVE8_BENCHMARKS.md` |

## Known limitations in shipped features

- HTML thumbnail browser path needs Playwright Chromium + toolchain; without
  them the tool returns `NEEDS_EXTRA` and the Pillow path still works.
- VCM transition markers must sit on an overlay track and exactly cover one
  timeline overlap of `duration_frames`.
- Partial-window captions/adjustments/grades stay v1 in the v2 bridge.
- Speed curves, ducking and loudness are v1-only.

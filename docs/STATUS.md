# Status matrix — evidence-based, 2026-12-04 (Wave 7)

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
| Speech cleanup (`set_audio_clean`: RNNoise + GTCRN + spectral) | `tests/test_audio_clean.py`, `test_audio_clean_gtcrn.py`; `bench/bench_audio_clean.py` | tested (Linux) — GTCRN SI-SNR +7.98 dB vs RNNoise +5.00 dB (synthetic); stereo image + constant speed covered |

## Still missing (honest)

| Area | What is missing | Why it is not advertised |
|---|---|---|
| RenderIR v2 delivery cutover | v1 still renders exports | adapter is opt-in (`render_plan_slice`), no MCP/CLI caller; parity subset only |
| V2 duck/loudness/masks/motion/blend>normal/HDR/captions/grades/VCM browser | explicit `UNSUPPORTED` in slice + adapter | each needs a new executor stage; never faked |
| VCM neighbor transitions | audible sides, styled sides, shared-clip overlaps, multiple overlaps per marker | refused with typed reasons; v1 native transition remains |
| VCM `local_offset_frames`, VCM clip speed/effects | refused in H3 | no module timeline / alpha-safe implementation |
| Windows/macOS sandbox + CI | code paths exist | only Linux executed here |
| VFR per-frame PTS table in probe | documented gap | `timemap` supports explicit tables; probe stays average-rate |
| GUI / Web Live Studio / marketplace / remote providers | optional | out of core release gate |
| Benchmarks | one 1080p software-x264 run | no GPU/4K numbers quoted |

## Known limitations in shipped features

- HTML thumbnail browser path needs Playwright Chromium + toolchain; without
  them the tool returns `NEEDS_EXTRA` and the Pillow path still works.
- VCM transition markers must sit on an overlay track and exactly cover one
  timeline overlap of `duration_frames`.
- Partial-window captions/adjustments/grades stay v1 in the v2 bridge.
- Speed curves, ducking and loudness are v1-only.

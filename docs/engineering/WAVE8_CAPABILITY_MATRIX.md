# WAVE 8 capability matrix — evidence-based, 2026-12-04 (Batch D)

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Host: Linux, Python 3.14, ffmpeg 8.0.1, Playwright 1.65.2 + managed
Chromium 1255, bwrap, uid 994. "tested" = a test in `tests/` exercises it
on this host. "needs platform run" = code + tests exist, only Linux was
executed here. "refused" = typed `UNSUPPORTED`/`NEEDS_EXTRA`, never faked.
Wave 7 rows are history (`WAVE7_CAPABILITY_MATRIX.md`, read-only); only
the Batch D delta is verdict here.

## VCM hybrid (delta since Wave 7)

| Capability | Status | Evidence |
|---|---|---|
| Neighbor auto-bind, plain silent sides (Wave 7) | tested (unchanged) | `test_wave7_vcm_neighbor.py` 14/14 green, untouched |
| Neighbor sides with static placement (mode fill/fit, numeric x/y, scale/scale_x/scale_y, flip) | tested (Linux, real Chromium) | `test_wave8_vcm_static.py`: 7 v1-geometry cross-checks (Pillow bake == v1 picture chain per key) + E2E (flip+zoom sides, v1 export 50–51 frames, duration 50/30 ±0.12, mid-frame == module output) |
| Plain-side decode path unchanged | tested | identity placement == `_fit_rgba` bytes; full Wave 7 suite green without edits |
| Style part of H3 cache identity | tested | `:style:<sha16>` tag; style change re-renders, repeat hits; plain entries keep exact keys |
| Rotation / deinterlace / tonemap / expression pan / unknown keys / out-of-range zoom-pan on sides | refused (`UNSUPPORTED` naming the key) | gate tests, no browser needed |
| Effects / masks / motion / speed / speed_curve on sides; any styling on the marker | refused (`UNSUPPORTED` naming the feature) | gate tests (message now says "beyond static placement") |
| Audible sides, short handles, shared-clip overlaps, multi-match markers | refused (`UNSUPPORTED`, unchanged semantics) | Wave 7 tests + unchanged code paths |
| Multi-overlap sequential disjoint folds | tested (Wave 7, unchanged) | `test_two_disjoint_folds_compose`, untouched |

## Benchmarks (new)

| Capability | Status | Evidence |
|---|---|---|
| 1080p software-x264 bench (lavfi → preview → storyboard → export) | tested (Linux) | `bench/bench_1080p.py`; full run 1920x1080p30 5 s: preview 4.6 s / export 1.6 s (export reuses the shared segment cache), 135 frames / 4.5 s exact fold, h264/yuv420p decodable; report `/tmp/vidcraft-bench-1080p-full.json` |
| Small-subset reproducibility pytest | tested | `test_wave8_bench_1080p.py`: 320x180/10 fps/1 s twice → identical dims/duration/frames (exact 9-frame fold), schema + codec + RSS-source asserts |
| GPU / 4K / cross-machine numbers | not quoted (honest) | script + docs state same-hardware comparisons only |

## Cross-platform / release (delta)

| Capability | Status | Evidence |
|---|---|---|
| Linux ruff + targeted pytest + wheel smoke + doctor | tested | gate-time outputs in `WAVE8_TASK_LEDGER.md` |
| CI file | read-only, verified unchanged | Linux-only matrix with Windows steps preserved; restoration = add `windows-latest` back to `os` before public beta |
| Windows/macOS execution | needs platform run | code paths exist; nothing in this batch ran there (no re-enable without user authorization) |
| Sequential styled folds (two disjoint overlaps, static placement on all four sides) | tested (Linux, real Chromium) | `test_wave8_vcm_plus.py`: 2 renders, distinct style-tagged cache keys, ids `L1/m1~xfade/R1/L2/m2~xfade/R2`, end 130; E2E per-fold blends (flip-h / zoom-2x / flip-v / fit-bars) + v1 export 130–131 frames, duration 130/30 ±0.12, per-fold mid-frame == module output; zero `src/` lines changed |
| Shared-clip overlap (one side feeding two consecutive folds) | refused (`UNSUPPORTED` naming the overlap) | `test_shared_side_handles_exhausted_refuses`: first fold exhausts the shared side's handles, second fold refuses instead of chaining consumed pixels; output-chaining stays out of scope |

---

# Wave 8 Batch A delta (streaming / decode / VFR / cache / audio)

Host: Linux, Python 3.14.6, ffmpeg 8.0.1, OpenCV 5.1.0, Playwright 1.65.2
+ Chromium 1255, bwrap uid 994. "tested" = a test exercises it here; "refused"
= typed error, never faked. Windows/macOS NOT_VERIFIED.

| Capability | Status | Evidence |
|---|---|---|
| Streaming v2 video render (O(1) retained frame memory, encoder backpressure) | tested | `test_wave8_streaming.py`: live-frame ≤2, 5 s vs 30 s RSS growth <160 MiB at 640×360; 1080p 30 s opt-in render; cancel and encoder-failure paths publish nothing |
| v2 renderer version | `/5` | streaming + pooled decoder + VFR selection; duck/loudness/caption stages were `/4` |
| Persistent decoder (one capture/source, sequential fast path, grab gaps, random/reverse seek, LRU cache) | tested | `test_wave8_decode.py` 8 tests; 9.45× sequential speedup vs per-frame open at 1080p |
| Still image on a video track loops (v1 semantics) | tested | `test_wave8_v2parity` loudness/duck differentials (PNG in `media_decode`); `is_single_frame_image` + cached Pillow loop |
| Exact VFR PTS scan + cache + prior-stamp frame selection | tested | `test_wave8_vfr.py` 10 tests on a real irregular fixture; cache hit without ffprobe; poisoned cache rescans; colours match per PTS |
| VFR + speed/ramp | refused (`UNSUPPORTED`) | `test_vfr_with_speed_is_refused` |
| Crossfade first/interior/last frame parity V1↔V2 | tested | `test_wave8_xfade.py`: 10/10 overlap frames within encode noise; V2 progress `k/d` |
| Chained V1 transitions `A>B>C` | tested (fixed) | both overlaps blend in one V1 export; 70–71 frames; no silent cut |
| Short-middle-source validation | tested (`SCHEMA`) | refused before render instead of a late `RuntimeError` |
| Cache content identity (source + audio SHA-256), canvas validation, concurrent staging | tested (opt-in `render_slice_cached` API; the MCP adapter uses `render_slice`, so this v2 cache is not a delivery path) | `test_wave8_cache.py`; in-place edit with restored mtime misses; wrong-resolution and short cache files re-render; V1 segments also hash source content |
| GTCRN blockwise inference (bit-exact, state carried) | tested | `test_wave8_audio_stream.py`: block 1/3/5/17/256/2048 vs full reference, max diff 0.0; RTF 0.57–0.61 for 10/60/300 s |
| GTCRN cache integrity + model-hash invalidation | tested | truncated WAV re-renders; model hash change produces a new key; unique staging tmp |
| Bundled GTCRN/RNNoise resources + atomic extraction + clean wheel install | tested | wheel contains both models + NOTICs; extraction test under 8 threads (nested paths, no partials); clean venv at `/` loads models and infers |
| V2 constant duck / loudness / static captions | tested (integrated) | `test_wave8_v2parity` differentials vs V1 |
| EditingBrief/EditPlan/EDL + `edit_plan` MCP tool | tested (integrated) | `test_wave8_director_contract/_e2e` |
| VCM static-placement sides + sequential styled folds | tested (integrated, real Chromium) | `test_wave8_vcm_static/_plus` |
| Audible VCM transitions, creative captions, alpha/matte contracts, shared design contract, 2.5D | NOT_IMPLEMENTED | listed in the ledger blockers; anything reached today is refused by the existing gates |
| Windows/macOS execution | NOT_VERIFIED | no platform run in this batch; CI remains Linux-only by the recorded user decision |

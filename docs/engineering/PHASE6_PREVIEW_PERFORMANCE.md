# Phase 6A — Interactive preview and rendering performance

Same-host measurements for the Phase 6A preview/rendering changes. Baseline
commit `805b78a` and the Phase 6A branch share identical dependencies and
FFmpeg-only delivery path. All numbers below are reproducible with
the evidence scripts under `/data/phase6-evidence/baseline/run_phase6_bench.py`
and `/data/phase6-evidence/benchmarks/bench_cache_put.py`; their JSON lives
outside Git (`phase6-evidence/baseline`, `phase6-evidence/benchmarks`,
`phase6-evidence/comparisons`). The checked-in `bench/bench_phase6_preview.py`
is a quick single-project smoke benchmark (720-frame V2 project + cache-put
scaling), not the full S/M/L/L10/X harness.

## Environment

| Item | Value |
|---|---|
| Host | Linux, 28 logical CPUs, ~30 GiB RAM (shared dev host) |
| Python / FFmpeg | Python 3.14.6, FFmpeg 8.0.1-3ubuntu2 (libx264/libx265/SVT-AV1/ProRes) |
| Acceleration | Encoders present, but no hardware backend was used or benchmarked; all renders are software x264 |
| Baseline | `805b78a` (Phase 5 merged; `src/` identical in `c2d3459`) |
| Method | Fresh workspace per run, deterministic synthetic fixtures, MCP preview latency (`preview` tool), cold project cache, 20-frame sequential + 12-frame random samples; medians/p95 from per-frame samples; full exports timed end-to-end through the background job API |

## Workloads

- **S** — 20 s vertical 1080x1920 @30, 5 footage cuts + 4 crossfades, 3 image overlays, 4 Vietnamese captions, narration. Audio under crossfades is a documented v1-only case, so S exercises the v1 reference fallback.
- **M** — 150 s 1920x1080 @30, 12 cuts, 3 image overlays, 10 Vietnamese captions, 15 narration clips. V2 slice path.
- **L** — 300 s 1920x1080 @30, 30 cuts, 6 overlays, 15 captions, 30 narration clips. V2 slice path.
- **L10** — 600 s 1920x1080 @30, 60 cuts. Preview only.
- **X** — 4K H.264, HEVC long-GOP, 24/60 fps clips, VFR clip, RGBA PNG sequence, 4K image: ingest + preview stress.

## Results (median unless noted)

| Metric | Baseline | After | Change |
|---|---:|---:|---:|
| MCP `create_server` (ms) | 0.01 | 0.01 | 0% |
| MCP import (ms) | 1190.7 | 1228.1 | +3.1% (noise) |
| M v2 cold frame @0 (ms) | 395.9 | 168.7 | **-57.4% (2.35x)** |
| M v2 cold captioned frame @2250 (ms) | 550.2 | 330.3 | **-40.0% (1.67x)** |
| M v2 sequential 20 (ms/frame) | 424.0 | 253.9 | **-40.1%** |
| M v2 random 12 (ms/frame) | 150.7 | 129.0 | -14.4% |
| M localized edit preview cold (ms) | 497.3 | 328.0 | **-34.1%** |
| L v2 cold frame @0 (ms) | 431.6 | 206.4 | **-52.2% (2.09x)** |
| L v2 sequential 20 (ms/frame) | 82.8 | 73.7 | -11.0% |
| L v2 random 12 (ms/frame) | 186.3 | 156.1 | -16.2% |
| L v2 scrub 10 (ms/frame) | 105.3 | 92.0 | -12.7% |
| L localized edit preview cold (ms) | 434.7 | 281.8 | **-35.2%** |
| L10 cold frame @9000 (ms) | 260.1 | 244.5 | -6.0% |
| L10 sequential 20 (ms/frame) | 93.3 | 83.0 | -11.1% |
| S v1 cold first frame (ms) | 37020 | 36946 | ~0% (full reference render unchanged) |
| S v1 second new frame (ms) | 530.6 | 524.4 | -1.2% |
| S v1 warm cached repeat (ms) | 28.7 | 28.7 | ~0% |
| S v1 sequential 10 (ms/frame) | 525.1 | 500.5 | -4.7% |
| M full export (s) | 123.6 | 123.1 | ~0% |
| M incremental export after caption edit (s) | 18.0 | 18.3 | +1.4% |
| M incremental export after audio edit (s) | 27.8 | 25.5 | **-8.1%** |
| M incremental export after asset replace (s) | 30.0 | 29.0 | -3.3% |
| L full export (s) | 243.2 | 244.2 | ~0% |
| L incremental export after overlay move (s) | 33.1 | 32.8 | ~0% |
| Peak RSS, parent benchmark process `VmHWM` (MB) | 1432.1 | 1386.1 | -3.2% |
| `PreviewFrameCache.put` at 3900 entries (ms) | 180.7 | 11.0 | **-94% (16.5x)** |
| `PreviewFrameCache.put` at 2000 entries (ms) | 91.5 | 6.0 | **-93.5%** |

Warm cache hits on repeated frames remain 10–29 ms (S `warm_repeat` 28.7 ms;
localized-edit `edited_frame_warm` M 10.7 ms / L 13.7 ms), well below the
250 ms target. The raw JSON's `warm_4` blocks request *new* frames, so their
`cache_hits: 0` samples are cold-cache renders, not warm-cache results; they
are not used for the warm-cache claim. Frame cache keys exclude audio-only
clip parameters (gain/fades/EQ/space/clean, project duck/loudness) while
including effective duration and live asset stat identity; timing edits to any
visual clip still invalidate all frames conservatively (correctness over hit
rate), so only content edits are localized.

Cancellation: a cold v1 request superseded inside a preview session is
cancelled and the replacement frame completes in 200 ms (after) vs 324 ms
(before); the superseded request returns `POLICY` in 293 ms vs 397 ms.

## What changed

1. **`PreviewFrameCache.put` no longer parses every sidecar on every write.**
   Under quota it does one cheap `os.scandir` pass (quota count/bytes, orphan
   PNG and temp cleanup); only when over budget does it parse/sort sidecars and
   evict the oldest 10% batch (cap 64). It also accepts known width/height
   from internal callers and skips a redundant PNG pixel decode, while still
   validating PNG framing, chunk CRCs, the IDAT zlib stream and IEND so a
   corrupt/truncated payload is never cached or served from memory.
2. **Lazy single-frame schedule.** V2 preview compiles no longer materialize
   `slice_frame_plan()` for every output frame (`O(timeline)`); the requested
   frame's entry is computed in `O(#sources)` by `frame_plan_entry()` and is
   covered by an exact parity test against the full schedule.
3. **Manifest-driven VFR metadata.** `plan_to_slice` reuses ingest-recorded
   `vfr_suspect` flags instead of spawning ffprobe for every source on a cold
   compile (legacy manifests without the key, or Windows where `st_ctime` is
   creation time, still probe).
4. **Static overlay/matte decode cache.** `_decode_native_image` caches RGBA
   decodes by path+mtime+ctime+size and returns copies; file changes are misses.
5. **Exact-size cover-fit fast path and copy-free compositing.** `_cover_fit`
   skips LANCZOS when source and canvas dimensions match; overlay compositing
   avoids full-canvas RGBA copies when no overlay is active.
6. **Caption burn raw output.** Single-frame ASS burns request raw RGBA output
   instead of a PNG round-trip (byte-identical pixels, ~70 ms/frame faster).
7. **V1 reference verification memo + audio-parameter-invariant key.** A new
   frame on an existing v1 reference skips whole-file SHA-256/ffprobe when
   path+stat+sidecar are unchanged; audio-only parameters (gain/fades/EQ/space/
   clean, project duck/loudness) no longer invalidate the video-only reference.
8. **Incremental reuse keeps the probe cache warm.** LRU mtime refresh is
   grace-windowed so a reused chunk's `ffprobe` cache key no longer changes on
   every render; SHA-256 verification still runs on every reuse.
9. **Cancellation checks** around V2 single-frame compose and v1 frame
   extraction (FFmpeg kill on cancel).

## Evidence provenance

Baseline JSON records `805b78a` (production `src/` identical to `c2d3459`).
The after JSON was captured from the 6A worktree before its final commit
(equivalent to `726bba1` for the hot paths). Follow-up commits harden cache
payload validation, manifest-stat trust (stat identity fields), memo copies,
the v1 frame signature duration field and docs; none changes the measured V2
hot-path algorithms or cache layout. Child-process peak RSS was unchanged
(1871.8 → 1872.2 MB in the evidence JSON). The evidence JSON's
`workload_M_v1_fallback` / `workload_L_v1_fallback` entries did not actually
enter the v1 fallback (their sampled frames missed the blend-mode overlay
window; backend `v2-slice`); they are not used in the tables above. `bench/bench_phase6_preview.py` is a
small reproducible smoke benchmark added to the branch (including an
over-quota eviction sample); the full S/M/L/L10/X evidence scripts remain
outside Git in `/data/phase6-evidence/`.

## Correctness evidence

- **160/160 sampled preview PNGs byte-identical** between baseline and Phase
  6A runs (same frame index/revision/quality across S/M/L/L10/X projects).
- **All sampled exports byte-identical** (`bytes_delta = 0` for S initial/transition-edit,
  M full/caption-edit/audio-edit/asset-replace, L full/overlay-move) and
  5-frame pixel comparisons per export show max absolute difference `0`.
- Existing preview/parity suites pass: `tests/test_wave9_preview_cache.py`,
  `tests/test_wave9_preview_frame.py`, `tests/test_phase2_cache.py`,
  `tests/test_wave7_plan_to_slice.py`, `tests/test_wave5_v2video.py`,
  `tests/test_wave12_parity.py`, `tests/test_wave13_fast_preview.py`, plus new
  `tests/test_phase6a_preview_perf.py`.

## Remaining bottlenecks and limits

- **V1 cold reference preview** still renders the full project once (S, a
  20 s / 552-frame vertical preview, shows ~37 s cold; its export is 43 s). This is the documented v1 fallback; no
  windowed v1 renderer was introduced in Phase 6A. On this branch the
  `preview` default timeout is still 30 s; callers previewing long/complex
  v1-fallback timelines should pass `timeout_ms` (up to 600000). The separate
  Phase 6B PR raises the default to 120 s after a real workflow hit that limit.
- **Captioned frames** pay a per-frame FFmpeg/libass subprocess (~140 ms after
  the raw-output change, was ~210 ms). Safe overlay caching was evaluated and
  rejected because libass compositing over transparency differs from burning
  over the base frame (max pixel diff > 200).
- **Long-GOP random seeks** on 1080p sources in uncaptioned long timelines
  remain decode-bound (L10 cold@9000 only -6%).
- **Exports** are mostly unchanged (Phase 6A targets preview/interactive
  paths); incremental audio-edit export benefits modestly from the probe-cache
  fix.
- Proxies and hardware acceleration were evaluated conceptually but not built:
  software decoding is not the dominant V2 cost (captions, downscale/PNG and
  long-GOP seeks are), and no GPU path was benchmarked or enabled. The default
  renderer remains FFmpeg software x264.

## Final-head verification

`bench/bench_phase6_preview.py` was re-run on the final Phase 6A head (after
cache PNG validation, asset `ctime` stamps, V1 font-stack keys and version
bumps): V2-slice cold first frame, warm cache hit and sequential/random seeks
remain in the ranges above; `PreviewFrameCache.put` measured ~8 ms at 2000
entries and ~276 ms at 4100 entries (over the 4000-entry quota, exercising the
batch-eviction path). Output JSON: `/data/phase6-evidence/benchmarks/final_phase6a_head_bench.json`.

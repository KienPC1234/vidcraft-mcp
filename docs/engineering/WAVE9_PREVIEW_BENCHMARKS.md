# WAVE 9 preview benchmarks (same-host, no cross-machine claim)

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Host: `Linux-7.0.0-43-generic-x86_64-with-glibc2.43`, Python 3.14.6,
56 logical CPUs, ffmpeg 8.0.1-3ubuntu2. Measurement date: 2026-12-04.
Script: `bench/bench_wave9_preview.py`. Raw report:
`/tmp/vidcraft-wave9-preview-bench.json` (local artifact; not committed).

## Fixture

A real 640x360p30 project with 4 solid-colour clips (3 s each) and 3 native
`transition.crossfade` overlaps of 12 frames. Authored 360 frames, rendered
324 frames. Frames are evaluated through the real v2 single-frame compositor
(`compose_slice_frame`) and the content-addressed disk/memory cache; no video
is encoded. Quality `standard` (longest edge 720, so the 640x360 canvas stays
native).

## Results (after the compiled-spec cache landed)

| Measurement | Median | p95 | Cache hits |
|---|---:|---:|---:|
| Cold seek (10 distinct frames) | 21.96 ms | 363.98 ms | 0/10 |
| Warm seek (same 10 frames) | **2.43 ms** | 2.47 ms | 10/10 |
| Sequential scrub (20 consecutive frames) | 10.81 ms | 11.63 ms | 0/20 |
| Random scrub (20 frames) | 18.46 ms | 55.39 ms | 3/20 |

- The cold-seek p95 is the one-time lowering/spec compilation and source
  probing; the median after the first frame is ~22 ms.
- Warm seek is a verified cache read (sidecar SHA-256 + PNG decode + size
  check), not a render.
- 47 frame entries used 69,601 bytes on disk; peak process RSS 207.2 MB.
- Before the compiled-spec cache, warm seek was ~225 ms because the V2 plan
  was rebuilt on every request. The cache is keyed by full project content +
  asset paths + nested sequences and is bounded to 8 compiled projects.

## 1080p fixture (same host)

Same 4-clip/3 s/3-crossfade project at **1920x1080p30**, quality standard:

| Measurement | Median | p95 | Cache |
|---|---:|---:|---:|
| Cold seek (10 frames) | 130.34 ms | 555.66 ms | 0/10 |
| Warm seek | **2.90 ms** | 3.04 ms | 10/10 |
| Sequential scrub (20 frames) | 69.57 ms | 72.44 ms | 0/20 |
| Random scrub (20 frames) | 105.08 ms | 348.55 ms | 3/20 |

47 entries = 84,950 B; build 2.60 s; peak RSS 928.7 MB. These are same-host
software measurements, not 4K/GPU claims.

## Single-frame Code Video overlay

On Linux, a 12-frame overlay at a 1920×1080 project canvas previously
took 4.18 s before an edit and 3.81 s after the edit to produce a cold
frame through the v1 reference path. The same Chromium fixture took
1.10 s and 1.06 s with the direct overlay path, and 26 ms for a cached
frame. These are single runs on one host. The test compares each
preview to the production export and verifies that editing the module
props invalidates the frame cache.

## What is *not* claimed

- These numbers are same-host local-artifact measurements, not independently
  reproduced by a second machine or reviewer.
- The 1080p numbers are a preview-compose benchmark, not a 4K/GPU or
  cross-platform claim.
- The v1 fallback (captions/VCM/grades) renders a content-addressed full
  reference preview on the first miss; its cold latency is project-length
  dependent and is not represented by the table above. Warm frame reads for
  the fallback are the same cache path.
- Continuous playback (Level 3) is not implemented or claimed.

## Reproduce

```bash
uv run python bench/bench_wave9_preview.py \
  --width 640 --height 360 --clips 4 --seconds-per-clip 3 --quality standard
```

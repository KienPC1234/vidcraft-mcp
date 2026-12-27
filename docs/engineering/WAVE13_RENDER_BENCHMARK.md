# Wave 13 Render and Soak Benchmarks

All measurements were collected on the Linux engineering host (`Linux-7.0.0-43-generic-x86_64-with-glibc2.43`, Python `3.14.6`, FFmpeg `8.0.1-3ubuntu2`) using identical scenes before/after optimization or with/without incremental caching.

## 1. Complex Interactive Preview (`W13-02`)

Command: `uv run --no-sync python bench/bench_wave13_preview.py`
Artifact: `/tmp/vidcraft-wave13-evidence/bench_preview/report.json`
Config: `640x360`, `30 fps`, `standard` preview quality, `peak_rss_kb: 233200`.

| Scenario | Baseline Backend | Current Backend | Cold 1st Base (ms) | Cold 1st Curr (ms) | 1st Speedup | Cold P50 Base (ms) | Cold P50 Curr (ms) | P50 Speedup | Warm P50 Curr (ms) |
|---|---|---|---|---|---|---|---|---|---|
| `matte_over_footage` | `v1-preview` | `v2-slice` | 682.22 | 271.75 | 2.51x | 185.46 | 33.20 | 5.59x | 2.55 |
| `ass_captions_over_vcm` | `v1-preview` | `v2-vcm-overlay` | 3132.94 | 2245.89 | 1.39x | 213.53 | 217.03 | 0.98x | 4.33 |
| `three_vcm_overlays` | `v1-preview` | `v2-vcm-overlay` | 8363.81 | 213.55 | 39.17x | 193.96 | 148.64 | 1.30x | 3.81 |
| `glb_footage_matte_captions` | `v1-preview` | `v2-vcm-overlay` | 3572.55 | 2425.27 | 1.47x | 268.94 | 237.69 | 1.13x | 6.95 |
| `dynamic_motion_xfade` | `v1-preview` | `v1-preview` | 3425.31 | 3863.92 | 0.89x | 187.67 | 249.27 | 0.75x | 4.80 |

Key observations:
- `three_vcm_overlays` cold first frame latency drops from `8,363.81 ms` (full `v1-preview` reference encode) to `213.55 ms` (`39.17x`) via pooled Chromium and direct compositing.
- `dynamic_motion_xfade` remains honestly routed to `v1-preview` (`V1_REFERENCE_ONLY`) and receives zero false speedup claim.
- All promoted paths achieved `warm_cache_hit_rate: 1.0` (`2.55 - 6.95 ms` P50).

## 2. Incremental Production Rendering (`W13-03`)

Command (re-run on final renderer code `3f01462`): `uv run --no-sync python bench/bench_wave13_incremental.py --out /tmp/vidcraft-wave13-evidence/bench_incremental/report.json`
Artifact: `/tmp/vidcraft-wave13-evidence/bench_incremental/report.json`
Project: `60.0s` (`1440` frames, `24 fps`, `640x360`, `12` shots), `peak_rss_kb: 94164`.

| Scenario | Total Sec | FFmpeg Sec | Reused / Total Chunks | Reuse Ratio | Audio Reused | Speedup vs Clean FFmpeg | Output Verification |
|---|---|---|---|---|---|---|---|
| `clean_full_baseline` | 11.154 | 6.829 | 0 / 0 | 0.000 | No | 1.00x | `1440`f, `60.0s`, `1,215,404 B` |
| `cold_incremental` | 7.839 | 7.836 | 4 / 18 | 0.222 | No | - | `1440`f, `60.0s`, `1,213,207 B` |
| `edit_1_single_title` | 1.982 | 1.979 | 17 / 18 | 0.944 | Yes | 3.45x | `1440`f, `60.0s`, `1,211,635 B` |
| `edit_2_vcm_prop` | 6.280 | 1.925 | 17 / 18 | 0.944 | Yes | 3.55x | `1440`f, `60.0s`, `1,211,583 B` |
| `edit_3_footage_replace` | 2.278 | 2.275 | 16 / 18 | 0.889 | Yes | 3.00x | `1440`f, `60.0s`, `1,213,313 B` |
| `edit_4_audio_only` | 5.710 | 5.707 | 18 / 18 | 1.000 | No | 1.20x | `1440`f, `60.0s`, `1,218,278 B` |
| `edit_5_transition` | 6.376 | 6.374 | 15 / 17 | 0.882 | No | 1.07x | `1428`f, `59.5s`, `1,209,553 B` |
| `edit_6_global_crf_res` | 3.980 | 3.976 | 3 / 17 | 0.176 | Yes | - | `1428`f, `59.5s`, `1,196,346 B` |

Note on `edit_2_vcm_prop`: browser re-rendering of the modified VCM package adds `~4.35s` to `total_sec` (`6.280s`), while FFmpeg chunk assembly takes `1.925s` (`3.55x` FFmpeg speedup with `17/18` chunks reused). Pixel equivalence (`MAE` within codec tolerance on dirty spans, `0.0` byte-exact stream copy on untouched chunks) is additionally enforced in `tests/test_wave13_incremental_render.py`.

## 3. Long-Form Production Soak (`W13-09`)

Command: `uv run --no-sync python bench/soak_wave13_longform.py`
Artifact: `/tmp/vidcraft-wave13-evidence/soak_longform/report.json`
Timeline: `14,400` authored frames -> `14,352` post-xfade frames (`598.0s`), `1280x720`, `24 fps`, mixed CFR+VFR footage, VCM 2D + 3D GLB, captions, audio ducking.

| Soak Phase | Measured Metrics |
|---|---|
| Phase 1: Initial Full Export | `92.565s` wall time, `816.95 MiB` peak RSS, `473.19%` CPU, `33` chunks (`6` reused, `27` rendered), `11,802,011 B` cache, `12,021,460 B` MP4, `0` leaked FDs (`19 -> 19`) |
| Phase 2: Mid-Timeline Revision | `3.991s` (`23.19x` vs Phase 1), `32/33` chunks reused, `1` chunk rendered, `audio_reused: true`, `untouched_mae_t30: 0.0`, `untouched_mae_t540: 0.0` |
| Phase 3: Random Access & Concurrency | Random seeks (`v1-preview`): frame `12` = `96,946.51 ms` (VCM+reference warm), frame `7212` = `1,755.88 ms`, frame `14320` = `2,748.20 ms`; `4` concurrent previews ran cleanly while background export `completed` |
| Phase 4: Cancellation & Orphans | Mid-encode status `cancelled`, `mid_encode_partial_exists: false`; mid-mux `mid_mux_cancelled: true`, `mid_mux_partial_exists: false`; `0` orphan processes |
| Phase 5: Corrupt Chunk Recovery | Corrupted `chunk_797234681a23f06e8abaa9247befadb60fe58fa0.mp4` auto-purged and rebuilt (`32/33` reused, `14,352` frames intact) |
| Phase 6: Disk Quota Eviction (`13 MiB`) | `stale_evicted: true`, `chunk_cache_bytes_after: 11,865,711` |
| Phase 7: Editable ZIP & Reopen | `78,295,891 B` ZIP, `2` VCM modules with `2` retained TSX sources, `0` missing assets, `14,400` timeline frames reopened, `0` final leaked FDs |

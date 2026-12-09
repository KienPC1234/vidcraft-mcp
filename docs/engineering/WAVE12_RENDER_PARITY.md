# Wave 12 · Render Parity Report

## Scope & Parity Fixtures (`tests/test_wave12_parity.py`)

All 12 tests in `tests/test_wave12_parity.py` ran against real managed Chromium and real FFmpeg/FFprobe on Linux (zero mocked renders), verifying frame counts, PTS alignment, pixel output within YUV 4:2:0 tolerance, audio timing, cache invalidation, and fail-closed dependency guards:

1. **Multiple simultaneous VCM overlays**: 2 simultaneous VCM layers (`v2-vcm-overlay`) and 3 simultaneous VCM layers (`v1-preview` fallback), random out-of-order frame seeks, repeat cache hits.
2. **Alpha & luma track mattes**: timeline static image overlay + matte (`v2-slice` cleanly refuses `track_matte` and routes to `v1-preview`), VCM overlay + matte (`v2-vcm-overlay` cleanly yields to `v1-preview`), matte asset SHA replacement invalidation (`preview-frame/3`), and pixel parity vs FFmpeg `alphamerge` reference.
3. **GLB Product Orbit over video source**: 3D GLB composited over real video footage, verifying preview vs exported MP4 frames.
4. **Native captions over VCM**: ASS captions rendered above full-frame VCM/GLB overlays (caption burn moved after `overlay_nodes` in `render/ffmpeg_backend.py`) without breaking Wave 11 parity or M1 golden fixtures.
5. **Dynamic transforms & motion on VCM**: animated pan/scale/opacity keyframes routed cleanly to `v1-preview`.
6. **Shared-clip sequential transitions with VCM**: `cA -> cB -> cC` transitions with FFT audio tone timing verification across folded frames.
7. **Source trims & rational FPS differences**: `src_in > 0` at `30000/1001` project FPS with `60/1` and `24/1` VCM/source rates.
8. **VFR footage with and without VCM**: variable-frame-rate sources preserving exact PTS frame mapping.
9. **Nested sequences**: mounted sequence parity, `project_content_signature` (`preview-project/2`) invalidation on in-place sequence asset replacement, and mounted sequence VCM trust enforcement.
10. **Boundary frames & transition interiors**: frame `0`, final frame `N-1`, and midpoint crossfade frames.
11. **Trust revocation, missing `.vcm`, cancellation, & isolation cache separation**: `VCM_UNTRUSTED` on revoke, `VCM_MODULE_MISSING` on deleted `.vcm`, `SandboxProfile(helper="none")` blocked under `ISOLATION_REQUIRED`, unisolated cache never reused when isolated, and audio-only edits leaving unaffected visual frame signatures intact.

## Performance & Production Benchmark (`bench/bench_wave12_parity.py`)

Evidence file: `/tmp/vidcraft-wave12-evidence/bench_parity/report.json` (Linux x86-64, managed Chromium + FFmpeg, `VIDCRAFT_BROWSER_ISOLATION=ISOLATION_REQUIRED`, `mode="linux-bwrap"`, `limits="cgroup+prlimit"`).

| Metric | Observed Value |
|---|---|
| Browser startup latency | `1,847.06 ms` |
| Cold preview P50 / P95 | `235.29 ms` / measured in report JSON |
| Warm preview P50 | `2.48 ms` |
| 2D VCM composite cold preview | `1,892.64 ms` |
| 3D GLB + VCM cold preview | `2,018.24 ms` |
| Production VCM export (isolated, 52 frames @ 30/1) | `4,193.98 ms` (`h264` + `aac`, FFprobe verified) |
| Benchmark peak RSS | `172.5 MB` |

## Demo D Preview vs Export Parity (`/tmp/vidcraft-wave12-evidence/demo_d/parity_report.json`)

| Sampled Frame | Backend | Channel MAE vs Exported `demo_d.mp4` | Threshold |
|---|---|---|---|
| `120` (Scene 1) | `v1-preview` | `1.0151 / 255` | `< 6.0` |
| `540` (Scene 2) | `v1-preview` | `0.7401 / 255` | `< 6.0` |
| `960` (Scene 3) | `v1-preview` | `1.3287 / 255` | `< 6.0` |

## Direct Preview Boundaries

Unsupported combinations (`track_matte`, `>=3` VCM layers, ASS captions, dynamic motion/transforms, native transitions with VCM, VFR+VCM, nested sequences) are never silently approximated in `v2-slice` or `v2-vcm-overlay`. They raise `_V2Refusal` internally and execute explicitly on `v1-preview` when `allow_v1_fallback=True` (or refuse cleanly when `require_fast=True`).

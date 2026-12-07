# WAVE 9 capability matrix — evidence-based checkpoint

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Host: Linux 7.0.0-43-generic x86_64, Python 3.14.6, ffmpeg 8.0.1-3ubuntu2,
56 logical CPUs. "tested" = a test in `tests/` exercises it on this host.
"refused" = typed error, never faked. Windows/macOS NOT_VERIFIED.

## Interactive preview (new)

| Capability | Status | Evidence |
|---|---|---|
| Project frame evaluation (any output frame) | tested for local/nested/VCM-refusal paths | `preview/evaluator.py`; first/last/gap/clip boundary/transition interior; `test_wave9_preview_frame` |
| V2 single-frame backend | tested | `compose_slice_frame` reuses `_frame_plan` + `_compose_output_frame`; 9-frame parity vs real v1 export mean-abs ≤14 |
| V1 reference fallback (captions/VCM/grades/nested) | tested for captions + preflight surfacing | content-addressed full v1 render + frame extract; caption parity vs v1 export ≤20; QA warns/blocks are surfaced, not silenced; VCM visual E2E not yet produced |
| Rational timestamps (30000/1001) | tested | `test_ntsc_30000_1001_rational_timestamp` |
| Content-addressed frame cache | tested | sidecar SHA-256/PNG/size validation, atomic publish, bounded eviction, project invalidation; 6 tests |
| Incremental invalidation | tested | audio/off-frame text no-op, transform re-key, **transition incoming-clip re-key**, **nested-sequence re-key**, asset SHA-256/VCM binding stamps, VCM trust checked before hit |
| Latest-request-wins scheduler | tested | separate bounded worker, priorities, aging, coalescing, cancel, **background cannot evict queued interactive**, **empty stream cancel no-op**; 13 tests |
| Sessions + idle expiry | tested | `preview/session.py`; open/touch/close/expiry; project mismatch rejected |
| Loopback preview transport | tested | token, loopback-only, 3 routes, bounded concurrency (503), 32 MiB cap, typed errors, stale/revision headers |
| Continuous playback | NOT_IMPLEMENTED | not claimed |
| Before/after VCM preview comparison | NOT_TESTED | fallback path exists; no Wave 9 VCM visual E2E |

## Strict preflight (new)

| Capability | Status | Evidence |
|---|---|---|
| No-op effect block | tested | `test_wave9_strict_preflight.py` |
| Hard-cut transition block | tested | `TRANSITION_NOT_RENDERED_AS_NAMED`, `TRANSITION_HANDLE_SHORT_AS_CUT`, `TRANSITION_GAP_AS_CUT` |
| LUT/font silent-loss block | tested (policy mapping) | `LUT_ASSET_UNKNOWN/KIND/OFFLINE`, `LUT_INVALID`, `FONT_UNVERIFIED`, `FONT_CLIP_UNRESOLVED`, `FONT_MISSING` |
| License gating (`DENIED`/commercial review) | tested | denied block, commercial policy/provenance block, personal warning, **nested-project DENIED asset block** |
| Strict export refuses before queueing | tested | `render_export(strict=true)` returns PREFLIGHT, no job; MCP `commercial=true` override tested |
| Explicit allowed fallback | tested | `allow_fallbacks=["EFFECT_NOT_RENDERED"]` keeps warning, passes |
| Existing export compatibility | tested | default `strict=false`; `test_delivery_surface` updated only for the additive parameter |

## Benchmarks (same host)

| Measurement | Result | Evidence |
|---|---|---|
| Warm scrub (0.64 MP project) | 2.43 ms median / 2.47 ms p95 | `bench/bench_wave9_preview.py`, `WAVE9_PREVIEW_BENCHMARKS.md` |
| Cold seek | 21.96 ms median / 363.98 ms p95 (one-time plan/probe) | same |
| Sequential 20-frame scrub | 10.81 ms median | same |
| Random 20-frame scrub | 18.46 ms median | same |
| Peak RSS | 207.2 MB | same |
| 1080p/4K/GPU/cross-machine | not quoted | honest limitation |

## Director asset workflow (Wave 9G)

| Capability | Status | Evidence |
|---|---|---|
| Derive requirements from missing footage | tested | `director_assets.derive_requirements`; skips satisfied asset ids; `test_wave9_director_assets` |
| Search candidates without download | tested (offline) + live keyless | `director plan_assets`; live Wikimedia/IA/Openverse search in Wave 10; per-requirement provider errors surfaced |
| Acquire explicit selections → brief with manifest ids | tested (local) + live keyless | `director acquire_assets`; `edit_plan` validates the returned brief; Demo A live |
| End-to-end provider asset → editable video | **VERIFIED (keyless live)** | `bench/demo_wave9_asset_to_video.py`: 2 Wikimedia JPEGs → EDL → patch → 5 previews → strict QA → 640x360/2.6 s MP4 (224,118 B) |
| Automatic creative selection | NOT_IMPLEMENTED | agent reviews candidates; engine never invents "best" |
| QA-guided revision plan automation | PARTIAL | strict QA returns codes + `allow_fallbacks`; revision remains agent-authored |

## Asset discovery / acquisition

| Capability | Status | Evidence |
|---|---|---|
| Pexels search/resolve (image + video) | implemented, offline-tested | `providers/pexels.py`; normalization + resolve fallback + 429; 5 tests |
| Pixabay search/resolve (image + video) | implemented, offline-tested | `providers/pixabay.py`; bounded item cache (no invented single-item endpoint) + key redaction; 5 tests |
| Deterministic ranking / dedupe / TTL cache / pagination | tested | `test_service_ranking_is_deterministic_and_cache_hits`, dedupe/pagination, cache TTL/eviction |
| License policy (`ALLOWED`/`REVIEW_REQUIRED`/`DENIED`/`UNKNOWN`) | tested | default refuses review; opt-in accepts; denied/unknown never acquire |
| SSRF/DNS/redirect/byte safety | tested offline | IP-pinned HTTPS, allow-list, private-IP rejection, redirect revalidation, oversize abort, compressed refusal, 429 structured |
| Safe acquisition + provenance ingest + quota | tested locally | real ingest into a real project; manifest `provenance`; SHA-256; quota; staging cleanup; 17 acquisition tests |
| MCP `asset_provider` search→approve→acquire→status | tested with mocked HTTP | `test_wave9_asset_mcp.py` 4 tests; no key material in output |
| **Live Pexels/Pixabay verification** | **NOT_VERIFIED** | no real provider key used; mocked contracts are not a live claim |

## Wave 8 baseline (unchanged)

Streaming v2 render, persistent decoder, VFR PTS, crossfade parity, GTCRN,
VCM styled sides/sequential folds, Director advisory brief→EDL, thumbnail
workflow remain as documented in `WAVE8_CAPABILITY_MATRIX.md`. Wave 9 preview
does not change V1 delivery bytes.

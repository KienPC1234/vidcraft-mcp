# Wave 13 Capability Matrix

Truthful platform and feature status verified against candidate `feat/wave13-production` (`ff0d38d` / `3f01462` code, base master `a4fd26c`).

## Subsystem Capability Overview

| Subsystem | Scope | Status | Verified Limits & Evidence |
|---|---|---|---|
| Timeline & Atomic Revisions | Typed patches, `dry_run` + `apply`, nested sequences, VFR rational clock | `VERIFIED` | Linux Core + Shards 0-3 (`1,736 passed, 10 skipped, 0 failed`) |
| Workspace & ZIP Handoff | Project reopen, transitive asset checksums, retained VCM TSX sources | `VERIFIED` | `tests/test_wave13_soak.py`, `bench/soak_wave13_longform.py` (`78.3 MB` ZIP, 0 missing) |
| Production Export (V1 FFmpeg) | Full timeline render, xfade audio/video, ASS/SRT captions, commercial policy gates | `VERIFIED` | `tests/test_wave11_render_parity.py`, `tests/test_wave5_hybrid_export.py` |
| Incremental Export | Content-addressed chunk caching, `-c:v copy` concat, atomic `.meta.json` validation | `VERIFIED` | `bench/bench_wave13_incremental.py` (`3.45x` title edit, `17/18` chunks; falls back on unsupported profiles/stubbed runners) |
| Interactive Direct Preview | V2 `v2-slice` / `v2-vcm-overlay`, bounded Chromium session pool | `VERIFIED` | See preview routing table below and `tests/test_wave13_fast_preview.py` |
| Code Video & GLB 3D | TSX/HTML/SVG/Canvas/Three.js `product-orbit`, `codevideo(action="scaffold")`, Tailwind auto-skip | `VERIFIED` | `tests/test_wave13_creative_primitives.py`, Cat B before/after trace |
| Browser Isolation (Linux) | `bwrap` namespaces, `prlimit`, systemd cgroup v2 / delegated cgroup / `/proc` RSS watchdog, driver PGID + reap wait | `VERIFIED` | `tests/test_wave13_security.py`, `tests/test_wave12_isolation.py`, Playwright driver remains `host_process_scrubbed_env` (`os_namespace_sandboxed=false`) |
| Browser Isolation (Windows) | `WindowsJobObject` (memory/process/CPU time), temp ACL hardening, AppContainer probe | `PARTIALLY_VERIFIED` | Native Windows CI not run on Wave 13 candidate SHA; AppContainer `NOT_IMPLEMENTED`; `ISOLATION_REQUIRED` fails closed (`SANDBOX_UNAVAILABLE`) |
| Browser Isolation (macOS) | Apple sandbox / Playwright lifecycle | `NOT_VERIFIED` | No macOS test hardware or CI |
| Neural TTS Warm Worker | VieNeu Turbo CPU warm worker, `3072 MiB` RSS cap, `TtsDiskCache`, crash auto-recovery | `VERIFIED (Linux)` | `tests/test_wave13_tts_hardening.py`, `bench/bench_wave13_tts.py` (`3.62x` warm, `834.1x` disk cache) |
| Multilingual Forced Alignment | Faster Whisper `tiny`/`small`/`medium`/`large-v3-turbo`, repetition-loop suppression | `PARTIALLY_VERIFIED` | `tests/test_wave13_speech_eval.py`, `bench/eval_wave13_speech.py` (synthetic stress verified; `natural_human_corpus_available=false`, `human_listening_completed=false`) |
| Autonomous Director & Evidence | `inspect_evidence` keyframes/diff/PCM16 stats, `post_edit_qa`, `revision_plan`, `attach_creative_review` | `VERIFIED` | `tests/test_wave13_review_evidence.py`, 5 live autonomous LLM categories (A-E) |
| Real MCP Client Compatibility | `mcp.ClientSession`, `fastmcp.Client`, raw NDJSON JSON-RPC 2.0, `codex-cli 0.174.0` isolated MCP registration | `VERIFIED` | `tests/test_wave13_mcp_clients.py`, `/tmp/vidcraft-wave13-evidence/mcp_clients/report.json` (`opencode` blocked by host daemon port conflict) |

## Complex Direct Preview vs V1 Reference Routing (`W13-02`)

| Scene Feature Combination | Route (`v2` vs `v1-preview`) | Status | Notes |
|---|---|---|---|
| Footage + static transform / flip (`blend="normal"`) | `v2-slice` | `DIRECT_PREVIEW_VERIFIED` | Exact pixel parity against V1 |
| Alpha / inverse-alpha / luma / inverse-luma matte on image overlay (`src_in`, `feather_px`) | `v2-slice` | `DIRECT_PREVIEW_VERIFIED` | `bench/bench_wave13_preview.py` (`5.59x` cold P50 speedup) |
| Luma / inverse-luma matte using video matte asset (`src_in`, `feather_px`) | `v2-slice` | `DIRECT_PREVIEW_VERIFIED` | Tested in `tests/test_wave13_fast_preview.py` |
| Static or `\kf` karaoke ASS captions over footage and VCM (`<= 6` layers) | `v2-slice` / `v2-vcm-overlay` | `DIRECT_PREVIEW_VERIFIED` | Shared `write_ass` + FFmpeg `ass` contract |
| 1 to 6 simultaneous VCM layers + pooled Chromium | `v2-vcm-overlay` | `DIRECT_PREVIEW_VERIFIED` | `bench/bench_wave13_preview.py` (`39.17x` cold first on 3 layers) |
| GLB `product-orbit` + footage + matte + ASS captions | `v2-vcm-overlay` | `DIRECT_PREVIEW_VERIFIED` | `tests/test_wave13_fast_preview.py` |
| Non-normal blend mode (`blend != "normal"`) | `v1-preview` | `V1_REFERENCE_ONLY` | V1 uses `yuv420p` blend behavior; intentionally not promoted |
| VCM overlays across `project.transitions` | `v1-preview` | `V1_REFERENCE_ONLY` | Exact transition-fold semantics kept in V1 |
| RGBA non-VCM video overlays, video `alpha`/`alpha_inv` mattes, dynamic `motion`, VFR+VCM, adjustments, `> 6` VCM layers | `v1-preview` | `V1_REFERENCE_ONLY` | Honest fallback preserved (`test_honest_fallbacks_preserved_*`) |

## Incremental Production Rendering Routing (`W13-03`)

| Timeline Property / Edit | Incremental Behavior | Status | Evidence |
|---|---|---|---|
| Clean 12-shot timeline (title, VCM prop, footage swap, audio-only, xfade edits) | Chunked `libx264`/`libx265` `-bf 0 -video_track_timescale 90000` + `-c:v copy` concat | `VERIFIED` | `bench/bench_wave13_incremental.py`, `tests/test_wave13_incremental_render.py` (`MAE=0.0` untouched chunks) |
| Mid-timeline caption / VCM / footage change | Dirty chunks re-rendered only; upstream/downstream unaffected chunks reused | `VERIFIED` | `17/18` reused (`3.45x`) on title edit; `32/33` reused (`23.19x`) on 10-min soak |
| Dynamic `motion`, non-VCM video overlay, video matte spans | Held in unsplit spans covering full dependent range | `VERIFIED` | `incremental.py` span coalescing prevents cross-chunk discontinuity |
| Global CRF / resolution change | Chunk keys invalidate affected chunks; independent audio bed reused | `VERIFIED` | `edit_6_global_crf_res` (`audio_reused=True`) |
| FPS resample, 10-bit HDR, rate-control two-pass/bitrate, non-MP4/MOV, monkeypatched runner | Explicit clean fallback to V1 full graph render | `VERIFIED` | `test_wave2_backend.py` + `fallback_reason` reporting |

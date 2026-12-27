# Wave 13 Release Gates

Candidate SHA (code): `ff0d38d` (runtime source identical to `3f01462`, branched from verified `master` `a4fd26c9c413ae1eda81336d7fb7f6917078a592`).
Release Verdict: **`CANDIDATE_WITH_LIMITATIONS`**

## Acceptance Gates (Gate A - Gate I)

| Gate | Requirement | Status | Observed Evidence & Boundaries |
|---|---|---|---|
| Gate A: Security | Verified isolation for supported execution modes with negative probes & fail-closed behavior | `PARTIALLY_VERIFIED` (`VERIFIED` Linux / `PARTIALLY_VERIFIED` Windows) | Linux `bwrap`+`prlimit`+cgroup v2 / `/proc` RSS watchdog (`137` kill at `32 MiB`) + driver PGID/prlimit + `/etc/passwd` & `https://` denials verified (`31` targeted security tests + Shard 0 `ff0d38d`). Playwright Node driver remains `host_process_scrubbed_env`. Windows `WindowsJobObject` + ACL helpers implemented, AppContainer `NOT_IMPLEMENTED`, native Windows CI not run on Wave 13 SHA. |
| Gate B: Preview Fidelity | Promoted direct-preview features match V1 production output within tolerances | `VERIFIED` | Track mattes (`5.59x` cold P50), timed/karaoke ASS captions, 1-6 VCM overlays (`39.17x` cold 1st), GLB+matte+captions promoted cleanly; `blend != "normal"`, `transitions + VCM`, `>6` VCM, dynamic motion stay `v1-preview` (`test_wave13_fast_preview.py`, `test_wave6_v2parity.py`). |
| Gate C: Incremental Rendering | Revisions reuse unchanged chunks while matching clean full export | `VERIFIED` | Refreshed on `3f01462`: 60s title edit `3.45x` (`17/18` chunks), VCM prop `3.55x` FFmpeg (`17/18`), footage swap `3.00x` (`16/18`), 10-min soak mid-edit `23.19x` (`32/33`, untouched `MAE=0.0`); `test_wave11_render_parity.py` & `test_wave13_incremental_render.py` pass. |
| Gate D: Autonomous Agent | Real LLM agents produce & revise videos from unfamiliar briefs over live MCP | `VERIFIED` | 5/5 categories (A-E) completed via `mcp_trace_proxy.py`; Cat E repaired 5/5 oracle defects without oracle leak (`0b1880ce` visual review verified). Categories A/B/C approved; D & E rated `revise` for visual composition. |
| Gate E: Creative Capability | Benchmark failures drive measurable authoring improvements | `VERIFIED` | Fixed 30s Tailwind probe hang + `.d.ts` pack bug; added `codevideo(action="scaffold")`. Cat B `VCM_SCHEMA_INVALID` `7->0`, `NEEDS_EXTRA` `3->0`, total errors `12->2`, manual `esbuild` eliminated, `.tsx` source retained. |
| Gate F: Speech Quality | Real-world pronunciation & alignment quality measured with human-labeled evidence | `PARTIALLY_VERIFIED` | `bench/bench_wave13_tts.py` (`3.62x` warm, `834.1x` disk cache) and 29-clip 4-tier Whisper stress + 64s drift (`75.1ms`) verified (`35 passed` with `VIDCRAFT_TEST_VIENEU=1 VIDCRAFT_TEST_WHISPER=1`). `natural_human_corpus_available=false`, `human_listening_completed=false`. |
| Gate G: Production Reliability | Long multi-layer timelines survive export, cancel, restart, corruption, and reopen | `VERIFIED` | 598.0s (`14,352f`, 720p) soak passed: `92.565s` full export (`816.95 MiB` RSS, 0 leaked FDs), `3.991s` mid-edit, mid-encode & mid-mux cancel with 0 partials/orphans, corrupt chunk recovery, quota eviction, `78.3 MB` ZIP reopen. |
| Gate H: Client Compatibility | Supported MCP clients verified end-to-end | `VERIFIED` | `tests/test_wave13_mcp_clients.py` (`2 passed in 7.63s` recorded in report): Python `mcp.ClientSession` stdio, `fastmcp.Client`, raw subprocess NDJSON JSON-RPC 2.0 (42 tools), plus isolated `codex-cli 0.174.0` MCP registration (`codex_mcp_add_list_get_ok=true`); `opencode` blocked by host daemon port conflict. |
| Gate I: Release Readiness | Cross-platform checks, packaging, and truthful docs align | `CANDIDATE_WITH_LIMITATIONS` | Linux gates all pass after final code commit; clean wheel builds and imports cleanly; docs reflect all platform and speech gaps; Windows integration CI on Wave 13 SHA and macOS remain `NOT_VERIFIED`. |

## Final Post-Edit Linux Verification Summary (`3f01462` / `ff0d38d`)

| Check Command | Scope | Result |
|---|---|---|
| `uv lock --check` | Lockfile integrity | Passed (`152 packages`) |
| `uv run --no-sync ruff check src tests bench/*wave13*.py bench/mcp_*.py` | Lint across source, tests, Wave 13 harness/benches | Passed (`All checks passed!`) |
| `uv run --no-sync mypy src` | Static typing across `src/` | Passed (`197 source files`, 0 errors) |
| `uv run --no-sync python .github/scripts/test_shard.py 0 4` (`ff0d38d`) | Sharded suite (1/4) | `418 passed, 2 skipped` (`295.70s`) |
| `uv run --no-sync python .github/scripts/test_shard.py 1 4` (`3f01462`) | Sharded suite (2/4) | `457 passed, 4 skipped` (`153.88s`) |
| `uv run --no-sync python .github/scripts/test_shard.py 2 4` (`3f01462`) | Sharded suite (3/4) | `467 passed, 4 skipped` (`233.05s`) |
| `uv run --no-sync python .github/scripts/test_shard.py 3 4` (`3f01462`) | Sharded suite (4/4) | `394 passed, 0 skipped` (`343.88s`) |
| Combined 4-Shard Linux Total | Full automated pytest suite | `1,736 passed, 10 skipped, 0 failed` |
| `VIDCRAFT_TEST_VIENEU=1 VIDCRAFT_TEST_WHISPER=1 uv run --no-sync pytest -v tests/test_wave12_tts_warm_worker.py tests/test_wave12_alignment.py tests/test_wave13_tts_hardening.py tests/test_wave13_speech_eval.py` | Opt-in real VieNeu CPU & Faster Whisper models (`ff0d38d`) | `35 passed in 81.61s` |
| `uv build` + clean venv wheel install + import | Distribution build & install smoke | Passed (`dist/vidcraft_mcp-0.1.0-py3-none-any.whl`) |
| `uv run --no-sync vidcraft-doctor` | Toolchain, ffmpeg/libass, Chromium, `bwrap`, `prlimit`, fonts | `GREEN` |

Note on skipped tests (`10` total across standard shards): optional GUI missing `dearpygui` (`1`), Windows-specific numeric UID / rootless UID mapping (`2`), slow 600s full-duration inside-pytest guard when `VIDCRAFT_SLOW_TESTS` unset (`2` across Wave 8 + Wave 13), fontconfig edge case (`1`), and opt-in speech/TTS tests (`4`: `test_wave13_speech_eval.py` and `test_wave13_tts_hardening.py` ran and passed inside the `35 passed` `VIDCRAFT_TEST_VIENEU=1 VIDCRAFT_TEST_WHISPER=1` speech gate above, while `test_tts_vieneu.py` (`VIDCRAFT_TEST_VIENEU=1`) and `test_stt_chunks.py` (`VIDCRAFT_TEST_STT_CHUNKS=1`) are separate opt-in gates).

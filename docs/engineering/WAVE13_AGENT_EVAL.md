# Wave 13 Autonomous Agent Evaluation

Covers `W13-04` (real autonomous LLM coding agents via stdio MCP), `W13-07` (`director(action="inspect_evidence")`), and `W13-08` (Tailwind probe hang fix + `codevideo(action="scaffold")` primitives with measured before/after run).

## 1. Autonomous Evaluation Architecture (`W13-04`)

Unlike Wave 12's deterministic Python API scripts, Wave 13 provisioned unfamiliar workspaces and raw assets and executed real autonomous `autonomous_video_agent` instances communicating exclusively through a live stdio JSON-RPC proxy (`bench/mcp_trace_proxy.py`).

- **No task leakage**: Independent reviewer `0b1880ce` verified `direct_prompt_or_task_leaks: false` and `oracle_references_in_traces_or_scratch: 0`; the Category E ground-truth oracle resides outside `VIDCRAFT_ALLOWED_ROOTS` (`/tmp/vidcraft-wave13-evidence/autonomous_eval_oracle/ground_truth_defects.json`).
- **Artifacts**: `/tmp/vidcraft-wave13-evidence/autonomous_eval/report.json`, per-category `traces/cat_*/mcp_summary.json`, and `/tmp/vidcraft-wave13-evidence/autonomous_eval/visual_review.json`.

## 2. Live Category Results (A-E Baseline Pre-W13-08)

| Category | Project ID | Final Output | Tools Called | `job_get` Polls | Errors | Total MCP Latency (s) | Peak Tree RSS (MiB) | Technical Check | ZIP Reopen | Visual Reviewer Verdict (`0b1880ce`) |
|---|---|---|---|---|---|---|---|---|---|---|
| A: Unfamiliar Footage Edit | `cat_a_edit_bb74f75b` | `9.0s`, `270f`, `1920x1080`, 2 streams (`h264`/`aac`) | 64 | 6 | 3 | 182.36 | 1881.64 | Passed (`rev=5`) | `ok=True`, `missing=[]` | `approved` (comp 4, pace 3, type 5, brief 4) |
| B: Original Motion Graphics | `regional_renewable_energy_telemetry_8a74a9cc` | `5.0s`, `120f`, `1920x1080`, `24fps` | 47 | 2 | 12 | 312.55 | 32393.47 | Passed (`rev=3`) | `ok=True`, 3 VCM hashes (`bundle.js` retained) | `approved` (comp 5, pace 5, type 5, brief 4) |
| C: Multilingual VI-EN Educational | `raft_consensus_leader_election_477afd56` | `14.5s`, `435f`, `1920x1080`, `30fps`, `aac` | 174 | 70 | 24 | 1434.17 | 28520.33 | Passed (`rev=8`) | `ok=True`, `RaftDiagram.tsx.txt.txt` retained | `approved` (comp 5, pace 4, type 4, brief 5) |
| D: Complex Hybrid VFX | `cat_d_hybrid_vfx_c94d6aa0` | `6.0s`, `180f`, `1920x1080`, `30fps`, `h264`/`aac` | 136 | 43 | 16 | 554.46 | 32500.75 | Passed (`rev=9`) | `ok=True`, 6 VCM hashes | `revise` (comp 3, pace 3, type 3, brief 4; centered captions obscure GLB prism) |
| E: Seeded Multi-Defect Repair | `w13_repair_eval_0e20527b` | `3.6s`, `108f`, `1920x1080`, `30fps`, `h264`/`aac` | 36 | 1 | 3 | 47.77 | 1776.12 | Passed (`rev=3`, `5/5` defects resolved) | `ok=True`, `has_creative_reviews=True` | `revise` (comp 3, pace 4, type 3, brief 5; seeded badge drops early & red rect crowds frame) |

Note on audio scores: all categories report `audio_mix_and_sync: null` with `human_listening_completed: false`; objective audio metrics recorded zero clipping across A (`mean=-19.8 dB`, `max=-9.6 dB`), C (`-16.8 LUFS`), D (`mean=-18.6 dB`, `max=-7.4 dB`), and E (`attenuated to -4 dB`).

Note on Category E defect recovery (`5/5` resolved without oracle exposure):
- `D1_OFFSCREEN_OVERLAY`, `D2_MISSING_FONT`, `D3_SHIFTED_CAPTION_PAST_AUDIO`, `D4_HARD_CUT_INSTEAD_OF_CROSSFADE`, and `D5_OVERLY_LOUD_CLIPPING_AUDIO` were all diagnosed via `qa_inspect` + `director(action="inspect_evidence")` and verified post-fix via `post_edit_qa`.

## 3. Failure Analysis and W13-08 Improvements

Across pre-W13-08 runs in Categories B, C, and D, traces revealed two recurring friction blockers:
1. **Manifest schema trial-and-error (`VCM_SCHEMA_INVALID`)**: Agents generated invalid manifest shapes on early `codevideo(action="build")` calls (`7` errors in Cat B, `7` errors in Cat C).
2. **`NEEDS_EXTRA` on `.tsx` builds (33-36s stalls)**: `toolchain.py` probed `/usr/bin/tailwindcss --version` unconditionally without `stdin=DEVNULL`, hanging past 30s (`TimeoutExpired`), even when compositions had no `.css` files. Agents had to work around this using manual `esbuild` calls, losing raw `.tsx` source retention in Cat B (`bundle.js.txt` instead of `main.tsx.txt`).

Targeted fixes shipped in W13-08:
- `src/vidcraft/codevideo/worker/toolchain.py`: Added `stdin=subprocess.DEVNULL` and made Tailwind probing lazy (only triggered when `.css` sources exist).
- `src/vidcraft/codevideo/build.py` & `worker/compiler.py`: Excluded `.d.ts` declaration files from pack/compile entry errors.
- `src/vidcraft/codevideo/primitives.py` & `mcp/tools/codevideo.py`: Added `codevideo(action="scaffold")` emitting a valid `manifest.json`, `index.html`, starter `main.tsx`, and typed helpers (`vidcraft_primitives.{js,d.ts}`).

## 4. Before / After Category B Comparison

Artifact: `/tmp/vidcraft-wave13-evidence/creative_before_after/comparison.json`

| Metric | Before (`cat_b` baseline) | After (`cat_b_after` post-W13-08) |
|---|---|---|
| `VCM_SCHEMA_INVALID` errors | 7 | 0 |
| `NEEDS_EXTRA` TSX build errors | 3 | 0 |
| Total MCP tool errors | 12 | 2 |
| Manual `esbuild` workaround needed | Yes (`true`) | No (`false`) |
| Retained editable `.tsx` in `.vcm` (`main.tsx.txt`) | No (`false`) | Yes (`true`, `15` retained source entries verified) |
| `tools_call_count` | 47 | 70 |
| `poll_count_job_get` | 2 | 40 |
| Clean export & ZIP reopen (`1920x1080`, `120f`, `24fps`, `rev=5`) | Passed | Passed (`crc_ok=True`, `vcm_shas_verified=3/3`) |

Honest caveat: Total tool calls increased from 47 to 70 in `after_cat_b_post_w13_08` specifically because the agent script polled a completed `job_get` 39 extra times reading top-level `res.status` instead of `res.data.job.status`.

## 5. Multimodal Inspection Contract (`W13-07`)

`director(action="inspect_evidence")` in `src/vidcraft/app/review_evidence.py` supplies objective evidence:
- Keyframe sampling (`auto` keyframes or explicit `sample_frames`), `previous_revision` MAE + `changed_bbox` bounding-box diffs.
- Bounded `<=60s` PCM16 audio inspection (integrated LUFS, true peak dBTP, clipping counts, silence intervals, caption-audio coverage).
- Deterministic `EvidenceFinding` envelopes (`SCHEMA`/`POLICY` bounds enforced cleanly, verified in `tests/test_wave13_review_evidence.py` and `fastmcp.Client` integration test).

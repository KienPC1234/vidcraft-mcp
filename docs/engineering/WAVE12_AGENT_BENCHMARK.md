# Wave 12 · Agent Workflow & Production Benchmark

## 1. MCP Job Progress & Polling Efficiency (`bench/bench_wave12_jobs.py`)

Evidence file: `/tmp/vidcraft-wave12-evidence/job_efficiency/report.json` (real MCP stdio + FFmpeg + Chromium).

| Workflow | Baseline MCP Calls | Wave 12 MCP Calls | Baseline `job_get` Polls | Wave 12 `job_get` Polls | Poll Reduction | Progress Notifications |
|---|---:|---:|---:|---:|---:|---:|
| Edit workflow (`edit_workflow`) | `23` | `16` | `7` | `2` | `71.43%` | `8` |
| Motion workflow (`motion_workflow`) | `124` | `33` | `103` | `15` | `85.44%` | `8` |
| **Combined** | **`147`** | **`49`** | **`110`** | **`17`** | **`84.55%`** | **`16`** |

- Live cancellation probe latency: `25.61 ms` (`final_status: "cancelled"`).
- Note: On `motion_workflow`, wall time was `232.70 s` vs `219.60 s` baseline (`-13.10 s` delta) due to Chromium/render variance while cutting MCP call overhead by 73% and `job_get` polls by 85.44%. Saved calls also reflect reading `new_revision` directly from `timeline_patch` instead of an extra `project_open` call and zero-poll cache hits.

## 2. Five-Category Agent Benchmark (`bench/bench_wave12_agent.py`)

Evidence directory: `/tmp/vidcraft-wave12-evidence/benchmark_ae/report.json`.
**Caveat**: `bench_wave12_agent.py` executes deterministic Python MCP stdio scripts (not an autonomous LLM planner with fault injection), uses synthetic 2–4 s 640x360 inputs, and approves VCM hashes via `TrustStore` in setup.

| Category | Completion Rate | Failed Actions | MCP Calls | `job_get` Polls | Render Count | Elapsed (s) | Peak RSS (MB) | Export Check (`ffprobe`) | QA (Blocks / Warns) | Unrelated Stable | ZIP Editable |
|---|---:|---:|---:|---:|---:|---:|---:|---|---|---|---|
| A: Traditional editing | `1.0` | `0` | `16` | `1` | `4` | `12.02` | `1,534.11` | `102` frames, `3.4 s`, `h264+aac` | `0 / 0` (post) | N/A | Yes (rev 3) |
| B: Code-generated graphics | `1.0` | `0` | `12` | `1` | `3` | `30.27` | `1,093.09` | `96` frames, `4.0 s`, `h264` | `0 / 0` (post) | N/A | Yes (rev 2, TSX retained) |
| C: Multilingual education | `1.0` | `0` | `18` | `2` | `3` | `47.88` | `1,456.20` | `120` frames, `4.0 s`, `h264+aac` + SRT | `0 / 0` | N/A | Yes (rev 3, VieNeu+Whisper) |
| D: Complex hybrid VFX | `1.0` | `0` | `17` | `1` | `3` | `43.71` | `1,785.57` | `66` frames, `2.2 s`, `h264+aac` | `0 / 0` (post) | N/A | Yes (rev 2, TSX+GLB) |
| E: Targeted project revision | `1.0` | `0` | `15` | `1` | `1` | `38.44` | `1,459.25` | `120` frames, `4.0 s`, `h264+aac` | `0 / 0` (post) | Yes (`frame 20` SHA equal) | Yes (rev 3, creative reviews) |
| **Total / Max** | **`1.0` (5/5)** | **`0`** | **`78`** | **`6`** | **`14`** | **`190.41`** | **`1,785.57` max** | **5/5 valid** | **`0` blocks** | **Verified** | **5/5 verified** |

## 3. Production Demos (`A`, `B`, `C`, `D`)

| Demo | Script | Evidence Dir | Output Specs | MCP Calls / Polls | Wall Time / Child Peak RSS | Verification Highlights |
|---|---|---|---|---|---|---|
| **Demo A** (Product Ad) | `bench/demo_wave12_product_ad.py` | `/tmp/vidcraft-wave12-evidence/demo_a` | `1920x1080`, `24 fps`, `864` frames (`36.0 s`), `h264` + `aac` stereo + SRT | `28` / `3` | `318.78 s` | `-18.1 LUFS`, `-8.5 dBTP`, `0` clips; lower-third captions, TSX+GLB+outer luma matte; ZIP reopened rev 2 |
| **Demo B v2** (Multilingual Edu) | `bench/demo_wave12_education_v2.py` | `/tmp/vidcraft-wave12-evidence/demo_b` | `1280x720`, `24 fps`, `1,440` frames (`60.0 s`), `h264` + `aac` mono + SRT | `53` / N/A (5 TTS + export) | re-run verified | VieNeu warm `2.27x` speedup (`12.18 s -> 5.36 s`), `-21.6 LUFS`, `-2.4 dBFS`, `0 TEXT_OVERFLOW_RISK`, `0 LICENSE_UNVERIFIED`, Scene 3 shift `+92` frames; ZIP reopened rev 7 |
| **Demo C** (Motion Reval) | `bench/wave11_mcp_motion.py` | `/tmp/vidcraft-wave12-evidence/demo_c` | `640x360`, `24 fps`, `1,080` frames (`45.0 s`), `h264` | `135` / `wait_ms=0` legacy | `242.67 s` | `post_export.blocks=[]`, PNG invariance (`rain-first == rain-repeat`), ZIP reopened rev 4 (`reopen_check.json`) |
| **Demo D** (Hybrid VFX) | `bench/demo_wave12_hybrid_vfx.py` | `/tmp/vidcraft-wave12-evidence/demo_d` | `1920x1080`, `24 fps`, `1,152` frames (`48.0 s`), `h264` + `aac` stereo | `45` / `5` | `795.33 s` | `-17.8 LUFS`, `-10.0 dBTP`, `0` clips; 2 Director QA revisions + creative reviews, preview-vs-export MAE `0.74–1.33/255`, ZIP reopened rev 4 |

## 4. Independent External-Agent Quality Review & Re-Audit (`46aab2e8`, `b95ff1d3`)

An initial independent read-only visual audit (`46aab2e8`) caught layout/contrast issues in the first demo scripts, which were then fixed and independently re-audited (`b95ff1d3`) across rendered PNGs and telemetry (no human ratings fabricated):
- **Resolved visual & QA defects**: Demo A and Demo D switched from centered `caption.punchy_vi` to `caption.lower_third` (zero GLB/HUD occlusion), ticker bleed-through removed, `orbit_s3` separated from `SECTOR-03` HUD reticle, Demo D luma matte shaped to frame the top-left telemetry card and `audio_metrics.json` added, Demo B v2 `SecondaryColour` softened to muted silver-gray `&H00C4B8B0` transitioning to white, `TEXT_OVERFLOW_RISK=0`, `LICENSE_UNVERIFIED=0`, voice headroom lowered `-3.0 dB` (`-2.4 dBTP`), and Benchmark A–E VCM canvas upgraded to `1920x1080` with soft vignette matte in `cat_d`.
- **Minor remaining synthetic-benchmark observations (`b95ff1d3`)**: `cat_e_r3_f90.png` places `"Scene One Revised"` centered over the ring, and the bottom-right frame counter in `cat_d` / `cat_e` has low green-on-green contrast over the lower plate.
- **Audio & human evaluation gap**: Naturalness, prosody, tone accuracy, bilingual code-switching intelligibility, and subjective A/V tightness cannot be verified without human listening evaluation.

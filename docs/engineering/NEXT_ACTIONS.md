# Engineering priorities

Use [current status](../STATUS.md) for verified behavior and
[engineering history](HISTORY.md) for past checkpoints.

| Priority | Work | Acceptance evidence |
|---|---|---|
| 1 | Validate native Windows preview, export, jobs, project storage, fonts and browser workflows | Recorded CI runs or equivalent native test runs on the current revision |
| 2 | Extend the Linux standalone Chromium wrapper to delivery and validate Windows isolation | Real wrapper, driver and process-tree budget evidence with typed refusal on missing prerequisites |
| 3 | Expand V2 parity one delivery case at a time | V1/V2 artifact comparison for frame count, timing, pixels and audio before promoting a feature |
| 4 | Extend VCM transition coverage for shared neighbors and dynamic styling | Playback evidence for chained transitions, static and dynamic placement, and explicit audio-track timing |
| 5 | Verify configured Pexels and Pixabay paths | Live search, verified acquisition, and stored rights evidence without logging credentials |

Use the [regression commands](../../CONTRIBUTING.md#checklist-before-pr).
Record supported subsets or newly verified platforms in [current status](../STATUS.md).

## Editor and workspace follow-up

| Order | Work | Acceptance evidence |
|---|---|---|
| 1 | Verify Windows editor and browser handoff | Exercise nested ZIP restoration, reviewed export, PNG resources and GLB compositing on a native Windows runner |
| 2 | Extend direct frame compositing | Verify multiple 2D and 3D overlays, native transitions and libass captions against the delivery renderer before enabling fast paths |
| 3 | Measure 3D timeline scrubbing performance | Report cold and warm P50/P95 capture time at vertical delivery sizes and identify browser or asset decode bottlenecks |
| 4 | Expand camera and animation controls | Verify editable object motion and a video-texture template with fixed frame timing |

See the [3D Code Video guide](VIDEO_3D.md) for Product Orbit and the remaining
3D features and verification.

## Media intelligence follow-up

| Order | Work | Acceptance evidence |
|---|---|---|
| 1 | Benchmark STT on consented English and Vietnamese footage with varied accents, noise and mixed speech | Report WER/CER, timing error, latency, and peak RAM for Tiny, Small and a higher quality tier before choosing defaults |
| 2 | Verify resumable STT on natural recordings and evaluate forced alignment | One-hour CPU memory and resume evidence, seam review, word alignment error |
| 3 | Sample CLIP around shot changes and benchmark multilingual transcript retrieval | Measure top-k moment recall and seek error on brief subjects and timestamped transcripts with queries in different languages |
| 4 | Evaluate OCR and speaker diarization as separate local backends | Record per-language OCR accuracy and timestamped speaker-turn errors with provenance and review cues |

Mixed-language speech decoding records a transcript-level language tag.
Per-cue language attribution for code-switched speech needs its own
ground-truth evaluation before the engine can emit it.

## Wave 12 follow-up (completed in Wave 13)

- [x] Expanded direct preview parity (`v2-slice` / `v2-vcm-overlay`) to image and luma-video track mattes, static and `\kf` karaoke ASS captions, and up to 6 simultaneous VCM layers with pooled Chromium reuse.
- [x] Added non-systemd Linux RSS watchdog, `delegated_cgroup_dir()` probe, `VIDCRAFT_UNTRUSTED_ISOLATION` default enforcement, and Playwright driver `prlimit` / PGID teardown.
- [x] Built `inspect_evidence` multimodal Director review, `codevideo(action="scaffold")` primitives, Tailwind probe hang fix, and live autonomous LLM agent benchmarks (Categories A-E).

## Wave 13 follow-up

| Order | Work | Acceptance evidence |
|---|---|---|
| 1 | Verify Wave 13 candidate SHA on native Windows CI and evaluate AppContainer | Full Windows integration shard run, native `WindowsJobObject` / ACL / VieNeu worker checks, and AppContainer feasibility verdict |
| 2 | Conduct blind human listening evaluation on natural VI/EN recordings | Native rater scores across Northern/Central/Southern Vietnamese and mixed code-switching using exported listening sheets |
| 3 | Add native Playwright Node driver OS namespace sandbox option where userns policy permits | OS-level isolation beyond scrubbed environment and `prlimit` |
| 4 | Improve Cat D & Cat E autonomous visual layout heuristics (GLB prism framing and lower-third caption hints) | Follow-up independent visual review achieving `approved` across all autonomous categories |
| 5 | Benchmark long-form 30-minute timeline soak (`VIDCRAFT_SLOW_TESTS=1`) on target production runner | Recorded RSS, FD count, incremental cache eviction, and export timing |

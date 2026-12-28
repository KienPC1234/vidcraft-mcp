# Engineering history

This page indexes past checkpoints. For supported behavior, see
[current status](../STATUS.md). For planned work, see
[engineering priorities](NEXT_ACTIONS.md).

## Wave A — CI repair (2026-12-02, base `e4b4c0b`, shipped via PRs #1–#2)

- Hermetic toolchain probe (`which` looked up at call time), storage atomic
  replace with bounded retry, package path canonicalization, sandbox fallback
  to uid 65534, STT `main.CPL` trap, audio bed `apad`/`atrim`, portable VFR
  `select` expression.
- ffmpeg 9.1 joint-render stall mitigated with version-gated 50 ms edge
  micro-fades. Phase 2.5 later found the real cause: ffmpeg 9.1 changed the
  native AAC default coder to `nmr`, which can spin forever on near-silent
  onsets (upstream #25580). The edge fades are replaced by `-aac_coder
  twoloop` on ffmpeg 9.x.
- Evidence: `tests/test_wave1_*`, `test_vcm_build`, `test_vcm_package`,
  `test_sandbox`, `test_audio_bed`, `test_vfr_e2e`.

## Expansion — Wave 4 (2026-12-02, `206991a`)

- Pillow thumbnail engine (`ThumbnailSpec`, templates, design tokens, A/B
  variants), RenderIR v2 still executor + parity slice, compositing and CPU
  `fx.*`/`tx.*` registry, frame ports, VCM composition/nesting + TSX
  components, image verbs (`white_balance`/`hsl`/`levels`), `set_layout`,
  eight Agent Skills, demos and bench harness.
- Evidence: `tests/test_expansion_*`, `tests/test_thumbnail*`,
  `tests/test_browser_executor.py`.

## Wave 5 — HTML production + hybrid VCM (2026-12-03, `75fdbf3` = PR #5)

- Real browser thumbnail path through the controlled toolchain, H3 frame-input
  VCM roles (`effect`/`transition`, straight-RGBA, opaque H.264),
  RenderIR v2 video slice (rational scheduling, cv2 decode, VCM ingest,
  content-addressed cache, cancel), scene runtime, skill evals groundwork.
- Evidence: `tests/test_wave5_*`, `test_hybrid_vcm_render`,
  `test_vcm_media_slots`.

## Wave 6 — production integration (2026-12-03, `238539f` = PR #7)

- VCM effect/transition roles wired through the timeline via frame ports;
  v2 video parity extensions (partial overlays, crossfade, constant speed,
  gain/mute, VCM placement); creative motion helpers; real MCP workflow
  evals; Windows RSS measurement and concurrent-write retry hardening;
  broken CLA workflow removed.
- Evidence: `tests/test_wave6_*`.

## Wave 7 — beta candidate (2026-12-04, `723c03a` + follow-ups)

- Storyboard reuses delivery-tagged previews; `render/plan_to_slice.py`
  executes the proven-exact v2 subset (cuts, native crossfade, rational
  speed, audio gain, static image overlays) while every other node refuses;
  neighbor-consumed VCM timeline transitions (silent footage, v1 post-fold
  clock); first-class `thumbnail` MCP tool (Pillow + Chromium, variants,
  manifest, policy gate); consolidated docs and matrices.
- Windows CI was green on `f7a5493` (run `47144130640`) and is temporarily
  disabled afterwards (Linux-first, user order).
- Evidence: `docs/engineering/WAVE7_*.md`, `tests/test_wave7_*`.

## Post-Wave 7 addition — speech cleanup (2026-12-04)

- `set_audio_clean` op: RNNoise via FFmpeg `arnndn` with the bundled
  `voice.rnnn` (local, CPU, no torch), GTCRN via a bundled ONNX model and
  `onnxruntime` (extra `audio-ai`, still no torch), or spectral `afftdn`;
  dry/wet strength + pre-denoise high-pass. v1-only; v2 refuses it.
- GTCRN parity pinned to the upstream streaming implementation (max abs
  3.1e-5); RNNoise measured a > 8 dB noise-gap drop. Stereo is cleaned with
  one linked mid gain (image preserved); constant speed and speed curves
  are supported. Synthetic SI-SNR bench: GTCRN +7.98 dB vs RNNoise
  +5.00 dB at 5 dB input.
- Evidence: `docs/AUDIO_CLEAN.md`, `tests/test_audio_clean.py`,
  `tests/test_audio_clean_gtcrn.py`, `bench/bench_audio_clean.py`.

## Wave reports

| Checkpoint | Recorded evidence |
|---|---|
| Wave 7 | [Capabilities](WAVE7_CAPABILITY_MATRIX.md), [parity](WAVE7_PARITY_REPORT.md), [release gates](WAVE7_RELEASE_GATES.md), [ledger](WAVE7_TASK_LEDGER.md) |
| Wave 8 | [Capabilities](WAVE8_CAPABILITY_MATRIX.md), [render parity](WAVE8_RENDER_PARITY.md), [V2 parity](WAVE8_V2_PARITY.md), [correctness](WAVE8_CORRECTNESS.md), [Director MVP](WAVE8_DIRECTOR_MVP.md), [benchmarks](WAVE8_BENCHMARKS.md), [release gates](WAVE8_RELEASE_GATES.md), [ledger](WAVE8_TASK_LEDGER.md) |
| Wave 9 | [Capabilities](WAVE9_CAPABILITY_MATRIX.md), [contracts](WAVE9_CONTRACTS.md), [Director workflow](WAVE9_DIRECTOR_WORKFLOW.md), [asset policy](WAVE9_ASSET_POLICY.md), [preview benchmarks](WAVE9_PREVIEW_BENCHMARKS.md), [security review](WAVE9_SECURITY_REVIEW.md), [final report](WAVE9_FINAL_REPORT.md), [release gates](WAVE9_RELEASE_GATES.md), [ledger](WAVE9_TASK_LEDGER.md) |
| Wave 10 and Production Library | [Provider verification](WAVE10_KEYLESS_ASSETS.md) |

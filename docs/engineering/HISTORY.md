# Engineering history — consolidated (waves A–6)

One-page record of earlier milestones. The authoritative current state is
`docs/STATUS.md` plus the `WAVE7_*` files; per-wave ledgers, demos, evals and
expansion notes were removed on 2026-12-04 (git history keeps every byte).

## Wave A — CI repair (2026-12-02, base `e4b4c0b`, shipped via PRs #1–#2)

- Hermetic toolchain probe (`which` looked up at call time), storage atomic
  replace with bounded retry, package path canonicalization, sandbox fallback
  to uid 65534, STT `main.CPL` trap, audio bed `apad`/`atrim`, portable VFR
  `select` expression.
- ffmpeg 9.1 joint-render stall root-caused (`adelay` + `alimiter` +
  mux; "aac: Queue input is backward in time") and fixed with version-gated
  50 ms edge micro-fades; ffmpeg 8 output byte-identical.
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
  one linked mid gain (image preserved) and constant speed is supported
  (curves refused). Synthetic SI-SNR bench: GTCRN +7.98 dB vs RNNoise
  +5.00 dB at 5 dB input.
- Evidence: `docs/AUDIO_CLEAN.md`, `tests/test_audio_clean.py`,
  `tests/test_audio_clean_gtcrn.py`, `bench/bench_audio_clean.py`.

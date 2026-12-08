# WAVE 7 V1/V2 parity report

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Base: `238539f`. Method: shadow execution — same project through V1
(`compiler` + `ffmpeg_backend`) and V2 slice (`executor_v2_video`),
compare frame count, duration, sampled pixels, audio timing, boundaries.

## Current parity (from W7-A audit + `tests/test_wave6_v2parity.py`)

| Feature | V1 | V2 slice | Differential test |
|---|---|---|---|
| Base concat, mixed rates, rational seek | yes | yes | mixed-fps seek exact; `map_source_frame` int math |
| Partial-window overlays (dx/dy/opacity) | yes | yes (slice-level) | pixel-exact `264-285`; PiP differential `372-408` |
| Constant speed (e.g. 2x) | yes | yes (slice-level) | differential @2x `451-481` |
| Crossfade (handles sufficient) | yes (silently cuts over-handle) | yes (slice-level; over-handle → SCHEMA, intentional) | `293-321` |
| Audio gain ±dB / mute | yes | yes (slice-level) | `503-570` |
| VCM PNG ingest + placement | via V1 hybrid | yes | `578-620` |
| Grade numerics / fx.* / caption stills | yes | yes (still delegation) | — |
| Speed curves / freeze / reverse | yes (`set_speed_curve`) | NO (`speed-curves:unsupported`) | — |
| Wipe/slide/dip transitions | yes | NO (`complex-transitions:unsupported`) | — |
| Audio ducking (sidechain) | yes (`sidechaincompress`) | NO (`audio-duck:unsupported`) | — |
| Loudness (`loudnorm` 1-pass/2-pass) | yes | NO (`audio-loudness:unsupported`) | — |
| Animated transforms / motion keyframes | yes | NO (`motion-masks-fx:unsupported`) | — |
| Masks / track mattes | yes | NO (node exists, unexecuted) | — |
| Blend modes > normal (video) | yes | NO (still-stage only) | — |
| VCM browser render (module timing/props) | via V1 hybrid | NO (`vcm-render:unsupported`) | — |
| HDR / 10-bit | yes (V1 tonemap + passthrough) | NO | — |
| Multi-track (V2/V3 stacking) | yes | NO (first video track only) | — |

## Promotion bridges (planned this wave, smallest-first)

| # | Bridge | Effort | Cerrará |
|---|---|---|---|
| P1 | `overlays_partial_window` lowering `captured` → `SliceOverlay` | S | PiP parity end-to-end |
| P2 | `transition-crossfade` node → slice `_frame_plan` | S | xfade parity end-to-end |
| P3 | constant-speed fast path (`Fraction(speed)`) | S | 2x/0.5x timelines |
| P4 | plan-audio → `SliceAudio` constructor | S–M | gain/mute end-to-end |
| P5 | caption-burn + full-plan adjustment in `_compose_output_frame` | M | captions/adjustments end-to-end |

Explicitly NOT in this wave: duck/loudness, animated motion/masks,
blend-modes>normal on video, VCM browser render in V2, HDR in V2 —
each needs a new executor stage. They stay `UNSUPPORTED`, never faked.
V1 remains the delivery path until the production feature matrix reaches
parity; no cutover in this wave.

## Known intentional difference: crossfade interiors

For still-image sides, v1 currently feeds a trimmed tail into `xfade` with
a full-length offset, so the overlap renders as pure A (endpoints and
outside-overlap frames agree with the adapter, interiors do not). The
adapter blends honestly through the CPU `tx.crossfade`. Differentials
therefore sample outside the overlap and pin endpoints; the interior is
covered by slice-level pixel tests (`test_crossfade_render_shrinks_and_blends`).
v1 output is never changed to match v2. This must be revisited if v1's
xfade clock is fixed.

## Review corrections (post-review)

- Adapter crossfade ids restricted to the v1-native `transition.crossfade`
  (`crossfade`/`tx.crossfade` execute in the slice but v1 never folds them).
- Audio `src_in` converts with the project rate (v1 never stamps audio),
  with a 25 fps differential pinning 30 frames → 1.2 s.
- Partial/off-chain `adjustment` nodes are refused globally by the adapter
  (they previously fell through the encode-chain walk silently).
- Overlay windows extend by one frame so the inclusive v1
  `between(t,start,end)` interval matches the slice's half-open window.

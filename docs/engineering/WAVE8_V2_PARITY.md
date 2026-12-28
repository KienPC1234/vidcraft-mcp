# Wave 8 Batch C — RenderIR v2 parity: duck / loudness / captions

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

> Batch record (historical). The consolidated current matrix, including
> streaming/decoder/VFR and the crossfade/audio-clock fixes, is in
> `WAVE8_RENDER_PARITY.md`.

Bridges three v1 project-audio/caption stages into the v2 slice, one
subset at a time, each with differential proof vs v1 (same project both
paths). V1 (`compiler` + `ffmpeg_backend`) is untouched and remains the
delivery path.

## What executes now (all in `render.executor_v2_video`, via `plan_to_slice`)

| Stage | Subset key | Mapping |
|---|---|---|
| Audio duck | `audio-duck-constant` | `AudioDuckPolicy`: threshold `round(10^(db/20),4)`, ratio/attack/release as v1 passes them; bus mixes → `sidechaincompress` → `amix` → `alimiter` 0.9, same ffmpeg 9.x `twoloop` AAC coder workaround as v1 |
| Loudness single | `audio-loudness-single` | `AudioLoudnessPolicy`: `loudnorm` `LRA=11` after the limiter |
| Loudness two-pass | `audio-loudness-two-pass` | measured bed first (`scan_loudness`), then linear gain; falls back to single-pass on measurement failure (the v1 rule) |
| Captions | `caption-static` | `SliceCaption`: full-plan static text through the v1 ASS writer + libass `ass` burn |

Each needs stereo beds, `gain_db` in [-60, 24], no fades/eq/space/
motion/curves (existing `_map_audio` gate), >= 1 voice AND >= 1 music
bed for duck, >= 1 audible bed for loudness, full-plan static text for
captions. `RENDERER_VERSION` bumped through `/4` (this batch) to `/5`
(streaming integration); cache keys
cover policies, bus tags and caption text.

## What still refuses (typed `UNSUPPORTED`, node + feature)

- Karaoke `words`, caption `motion`, partial-window captions.
- Non-numeric duck params, unknown loudness `mode`, empty voice/music
  buses, ducking under a folded transition (`audio-over-xfade`).
- Legacy raw-dict `audio_duck`/`audio_loudness` spec fields (the typed
  `duck`/`loudness` fields carry the proven subset instead).

## Deliberate non-changes (frozen-test pins)

- `lowering.PARITY` stays `audio_duck`/`audio_loudness` = `captured` and
  the project-level blocks stay: `tests/test_render_parity.py` pins both.
  The adapter ignores diagnostics and proves the subset from the graph.
- `PARITY_V2VIDEO["audio-duck"/"audio-loudness"]` stay `unsupported`
  (pinned by wave 6); the proven subsets advertise under new keys.
- `ir_v2.py` / `lowering.py` need no edits: `duck`/`loudness`/`caption`
  nodes were already typed; no promotion until the harness pins flip.

## Proof

`tests/test_wave8_v2parity.py` (10 tests): 3 v1-vs-v2 differentials
(duration exact; duck levels agree < 2 dB + music-band drop > 3 dB in a
voice window on both paths; LUFS agree < 1.0 dB with both hitting the
target; caption pixels mean-diff < 8 with Unicode text), adapter
consumption unit, cache-key axes, and refusal codes. Gates green:
`ruff check src tests`, wave8 + wave7 + wave6 + `test_render_parity` +
`test_render_ir_v2` + `test_wave5_v2video` (106 passed, 1 env-skipped:
managed Chromium not configured).

## Next batch

- Promote `PARITY` entries once a batch owns the harness-pin updates.
- Caption motion/karaoke/partial windows (libass timing extends
  naturally; needs its own differentials).
- Duck empty-bus silent-mirror vs refuse decision. Plain audio beds now
  follow the folded crossfade clock (`audio_start_shift`), so the remaining
  `audio-over-xfade` refusal is specific to the duck bus policy.

## Wave 8 Batch V2-plus — decisions (no promotions, refusals pinned)

Evaluated promotion of `lowering.PARITY["audio_duck"/"audio_loudness"]`
from `captured` against the base-commit differentials
(`tests/test_wave8_v2parity.py`: duck levels agree < 2 dB with a
> 3 dB music-band drop in the voice window on both paths; LUFS agree
< 1.0 dB with both hitting target; caption pixels mean-diff < 8).
Verdict: **kept `captured`, no `test_render_parity.py` pin changes.**
The differentials prove *adapter+slice* execution from the graph (the
adapter ignores diagnostics by design), while lowering still emits the
unconditional project-level block — and `promoted` contractually means
"no block". Flipping the table without a conditional unblock would lie;
adding one would duplicate the full adapter gate in the lowerer
(numeric policy checks, post-still-bed-drop bus non-emptiness, xfade
exclusion, per-bed mappability) and risk the two gates diverging into
silent-executable claims. The proven status stays honestly advertised
where it is proven: `ADAPTER_SUBSET` (`audio-duck`/`audio-loudness`/
`captions` = `consumed`) and `PARITY_V2VIDEO` (`audio-duck-constant`,
`audio-loudness-single`/`two-pass`, `caption-static` = `supported`).

Kept refused (each pinned by a test, never silently dropped):

- Duck empty bus — **keep refusing (option (a))**. v1 renders silent
  here (`ffmpeg_backend._mix_audio` returns None -> mux without audio;
  lowering mirrors with `DUCK_NO_VOICE` warn + silent mux), so muxing
  silence-as-signal in v2 would let a video-only output pass as a
  successful duck. Pinned by
  `tests/test_wave8_v2plus_pins.py::test_duck_empty_music_bus_refuses_not_silent`
  (music bus = only a still-image overlay bed, dropped exactly as v1
  drops it -> `UNSUPPORTED` naming node `duck` + feature `audio-duck`).
- Duck + crossfade — **keep refusing**. The v1 post-xfade output clock
  (`_xfade_shift` on audio delays) is unmodeled in the slice. Pinned by
  `test_duck_under_xfade_refuses_naming_node_and_feature` (`UNSUPPORTED`
  naming node `mux` + feature `audio-over-xfade`).
- Caption karaoke `words` / `motion` / partial windows — stay
  `UNSUPPORTED` with three distinct reasons (verified: existing
  `test_refusals_name_node_and_feature` covers karaoke, motion and
  partial windows as three separate projects, each refused with its own
  message; no new stage).
- `audio_clean` (RNNoise, v1-only) — stays explicitly refused in both
  layers (verified: existing
  `tests/test_audio_clean.py::test_v2_lowering_blocks_audio_clean`
  pins the lowering `block` naming `audio_clean` and the adapter
  `UNSUPPORTED` with feature `audio-clean`; no new test needed).

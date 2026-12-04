# Audio cleanup — recorded speech noise removal (v1)

`set_audio_clean` removes steady noise from recorded voice on audio-track
clips before corrective EQ. Two engines, both offline, CPU-only:

| Engine | Implementation | Model | Status |
|---|---|---|---|
| `rnnoise` (default) | FFmpeg `arnndn` | bundled `voice.rnnn` (RNNoise) | tested on Linux (real ffmpeg; noise-gap RMS drop > 8 dB) |
| `gtcrn` | ONNX Runtime (extra `audio-ai`) | bundled `gtcrn.onnx` (MIT) | tested on Linux (upstream-reference parity 3e-5; linked-gain stereo) |
| `spectral` | FFmpeg `afftdn` | none | tested on Linux (mild smoother; changes the signal, not a strong remover) |

No Python ML dependency for `rnnoise`/`spectral`; `gtcrn` needs only
`onnxruntime` (never torch). No network call, nothing downloaded at render
time. If a required engine is unavailable, the render fails with
`NEEDS_EXTRA`/`UNSUPPORTED` and names the install step — never a silent
bypass.

## GTCRN (modern, still no torch)

GTCRN (2024, MIT) is a 48.2 K-parameter streaming enhancer that beats
RNNoise on VCTK-DEMAND/DNS3. The wheel ships a single-file ONNX export
(1.38 MB, weights inlined) produced once from the upstream DNS3
checkpoint; inference uses `onnxruntime` + numpy only.

```bash
uv sync --extra audio-ai        # onnxruntime, ~15 MB
# then: {"op":"set_audio_clean","clip_id":"...","engine":"gtcrn","strength":0.9}
```

- Runs at 16 kHz internally (host resamples to/from 48 kHz with the pinned
  ffmpeg). Stereo is processed with **one linked mid-signal gain applied to
  both channels**, so inter-channel level/phase (the stereo image) survives
  instead of collapsing to dual mono.
- Constant speed and speed curves are supported: the whole source span the
  clip reads is cleaned once, then the existing `atempo`/ramp decode maps it
  onto the timeline.
- Cached per clip window (`cache/audio_clean/<sha>.wav`): model hash +
  asset digest + source window + strength + highpass.
- Parity: STFT vs torch 3.9e-6, ONNX vs torch streaming 2.1e-5, end-to-end
  vs the upstream streaming reference max abs 3.1e-5
  (`tests/test_audio_clean_gtcrn.py`).

## Measured quality (synthetic, reproducible)

`uv run python bench/bench_audio_clean.py --seconds 6` — espeak-ng clean
speech + deterministic amplitude-modulated pink/white noise at 5 dB input
SNR, delay-aligned SI-SNR (denoisers add algorithmic delay; comparing raw
samples would punish phase instead of quality):

| Engine | SI-SNR out | Δ |
|---|---|---|
| input | 5.00 dB | — |
| `gtcrn` | **12.98 dB** | **+7.98 dB** |
| `rnnoise` | 10.00 dB | +5.00 dB |
| `spectral` | 5.15 dB | +0.15 dB |

Caveat: synthetic speech/noise, one host, one seed. Numbers are not a
DNS3/road-noise claim; run the script on your own recordings before
choosing. This is why GTCRN is the recommended engine when its optional
runtime is installed.

## Op

```json
{"op": "set_audio_clean", "clip_id": "A1_C1",
 "engine": "rnnoise", "strength": 0.8, "highpass_hz": 80}
```

- `engine`: `rnnoise` | `spectral` | `gtcrn`.
- `model`: bundled id, currently only `voice` (RNNoise); GTCRN uses its own
  bundled ONNX file and ignores this field.
- `strength` 0.05..1: dry/wet blend for RNNoise (amix, normalize=0); maps
  the afftdn reduction (1..30) for spectral.
- `highpass_hz` 0..300: high-pass before the denoiser (0 = off).
- `enabled: false` clears the setting. Audio-track clips only; dry-run and
  `op_inspect` show the same schema.

Pipeline position: channel layout → **cleanup** → EQ → SFX space → gain →
fades → timeline delay → mix → limiter → loudness.

## Model provenance

`src/vidcraft/resources/models/rnnoise/voice.rnnn` is `cb.rnnn` from
[GregorR/rnnoise-models](https://github.com/GregorR/rnnoise-models)
(`conjoined-burgers-2018-08-28/`), selected for recorded-voice noise.

- sha256 `f1357c4e5be9dee8467bead486dfced2d75b640c26ad0b594fa7f102322371d9`
- 299,741 bytes; upstream states the model files are not subject to
  copyright; RNNoise itself is BSD-3-Clause (see the NOTICE beside it).

Replacing the model is a source change: swap the `.rnnn`, update the
sha in this file and in the NOTICE, and re-run `tests/test_audio_clean.py`.

## Honest limits

- **v1 only**: RenderIR v2 refuses the setting (`audio-clean`,
  `UNSUPPORTED`), so it can never be dropped silently; V1 remains the
  delivery path.
- Both models are speech models: they can dull consonants or suppress
  non-speech material (music, sustained tones) at `strength=1`. Start at
  0.7–0.9 and listen.
- RNNoise mostly removes *stationary* noise (hiss, hum, fan); GTCRN also
  reduces non-stationary beds but neither surgically removes clicks, wind
  gusts, or a second speaker.
- GTCRN resamples to 16 kHz internally (full-band detail above 8 kHz is
  not restored); the linked-gain stage preserves the stereo image but does
  not add spatial processing.
- Not comparable to cloud "studio sound" models; no GPU path is claimed.
- Rendering is deterministic on one host/build for the same inputs, but
  output bytes may differ across ffmpeg builds (filter implementation).
- Bundled models add ~1.7 MB to the wheel (RNNoise 300 KB + GTCRN 1.38 MB).
- Windows CI is currently disabled (Linux-first); the ONNX/ffmpeg paths
  are platform-neutral but not verified on Windows in this pipeline.

## Long recordings and cache integrity (Wave 8)

- GTCRN inference and reconstruction are blockwise: STFT frames are built in
  blocks (default 2048 ≈ 33 s at 16 kHz), the model's streaming state
  (`conv_cache`/`tra_cache`/`inter_cache`) is carried across blocks, and the
  inverse is overlap-added directly into the output. This is not an
  approximation with cross-fades: `tests/test_wave8_audio_stream.py` compares
  block sizes 1, 3, 5, 17, 256 and 2048 against the full-frame reference on
  non-hop-aligned signals and asserts **bit-exact** arrays (max abs diff 0.0).
  No seams, no duplicated or missing samples, exact output length.
- The pre-Wave-8 path built a `frames × 512` integer index matrix plus a full
  enhanced-spectrogram list; at 1 h/16 kHz that was ~1.4 GB of intermediates
  before model work. Those intermediates are now block-bounded. The decoded
  clip window and the returned cleaned array are still O(window) — a fully
  piped decode→model→encode path is the documented next step.
- Measured on the reference host (`bench/bench_gtcrn_stream.py`, block 2048):
  10 s → 6.05 s (RTF 0.605, 96.5 MiB), 60 s → 35.73 s (RTF 0.596,
  141.6 MiB), 300 s → 171.57 s (RTF 0.572, 249.7 MiB). Same-host numbers,
  not a cross-machine claim; no GPU involved.
- Cleaned-WAV cache hits are validated with `soundfile` (48 kHz, stereo,
  expected duration within tolerance); a truncated/wrong-shape cache file is
  a miss and is re-rendered. The staging filename is unique per process, so
  concurrent renders cannot publish each other's partial WAV.
- The cache key pins the model SHA-256, the asset digest, the exact window,
  strength and high-pass. Replacing the model invalidates every entry
  (tested). The bundled GTCRN model is included in the built wheel; a clean
  install from an unrelated CWD loads it and runs inference (verified with
  `vidcraft_mcp-0.1.0-py3-none-any.whl`). Zip-backed resource extraction now
  creates nested directories and publishes atomically.

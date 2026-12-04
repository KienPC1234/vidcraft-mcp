# Audio cleanup — recorded speech noise removal (v1)

`set_audio_clean` removes steady noise from recorded voice on audio-track
clips before corrective EQ. Two engines, both offline, CPU-only:

| Engine | Implementation | Model | Status |
|---|---|---|---|
| `rnnoise` (default) | FFmpeg `arnndn` | bundled `voice.rnnn` (RNNoise) | tested on Linux (real ffmpeg; noise-gap RMS drop > 8 dB) |
| `gtcrn` | ONNX Runtime (extra `audio-ai`) | bundled `gtcrn.onnx` (MIT) | tested on Linux (upstream-reference parity 3e-5) |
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

- Runs at 16 kHz mono internally (host resamples to/from 48 kHz with the
  pinned ffmpeg), so stereo imaging is lost on the cleaned clip.
- Requires constant `1x` speed (speed/curve refused with `UNSUPPORTED`).
- Cached per clip window (`cache/audio_clean/<sha>.wav`): model hash +
  asset digest + window + strength + highpass.
- Parity: STFT vs torch 3.9e-6, ONNX vs torch streaming 2.1e-5, end-to-end
  vs the upstream streaming reference max abs 3.1e-5
  (`tests/test_audio_clean_gtcrn.py`).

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
- RNNoise is tuned for speech, not music; it can dull consonants at
  `strength=1`. Start at 0.7–0.9 and listen.
- It removes *stationary* noise (hiss, hum, fan). Clicks, wind gusts, and
  a second speaker are not surgically removed.
- Not comparable to cloud "studio sound" models; no GPU path is claimed.
- Rendering is deterministic on one host/build for the same inputs, but
  output bytes may differ across ffmpeg builds (filter implementation).
- Bundled model adds ~300 KB to the wheel.

# WAVE 8 render parity — V1 delivery vs RenderIR v2 slice (2026-12-04)

> Checkpoint record. See [current status](../STATUS.md) for supported behavior.

Baseline: `14af989` (master). Integration branch: `feat/wave8-consolidated`
(local only). V1 (`compiler` + `ffmpeg_backend`) remains the delivery path;
the v2 slice is opt-in and refuses everything outside the proven subset.

## Renderer identities (bumped this wave)

| Component | Version | Why |
|---|---|---|
| `render.executor_v2_video.RENDERER_VERSION` | `vidcraft-v2video/5` | `/4` added v2 duck/loudness/static captions; `/5` adds streaming encode, pooled decoder, VFR frame selection, xfade `p=k/d` |
| `render.ffmpeg_backend.SEG_RENDER_VERSION` | `vidcraft-seg/2` | xfade `offset=0` fix + delivery `pix_fmt` in the segment key |
| `render.codevideo_render.RENDERER_VERSION` | `vidcraft-codevideo-render/2` | unchanged this batch |
| `render.scene_runtime.RENDERER_VERSION` | `vidcraft-scene-runtime/1` | unchanged |

## Supported v2 subset (executed, tested)

| Feature | Semantics | Evidence |
|---|---|---|
| Rational schedule | exact integer frames at `fps_num/fps_den`, NTSC included | `test_wave5_v2video` scheduler tests |
| Streaming encode | one composed frame written to encoder stdin at a time; pipe = backpressure | `test_wave8_streaming` (bounded live frames, RSS scaling, 1080p 30 s) |
| Image / colour / video decode | Pillow stills; pooled cv2 video; still-on-video-track loops (v1 semantics) | `test_wave8_decode`, `test_wave5_v2video` |
| VFR PTS table | exact rational scan, prior-stamp mapping, verified frame-index seek (sequential fallback); the plan→slice bridge attaches cached tables automatically; speed must be 1/1 | `test_wave8_vfr` (real VFR fixture, colour-mapped plan→slice→mp4 render) |
| Constant speed | exact rational `speed_num/speed_den`; float/curve/freeze/reverse refused | `test_wave6_v2parity` |
| Cut + crossfade | overlap inside source windows, progress `k/d` (first overlap all A, last `(d-1)/d`), output shrinks by `d` | `test_wave8_xfade` (frame-by-frame V1/V2, chained folds) |
| Audio passthrough / gain / mute | per-bed gain then timeline delay; all-muted = silent | `test_wave5_v2video` A/V duration assertions |
| Duck (constant policy) | v1 sidechain chain over voice/music buses | `test_wave8_v2parity` differential (<2 dB) |
| Loudness single/two-pass | v1 `loudnorm` master bus, measured linear gain | `test_wave8_v2parity` differential (<1 dB LUFS) |
| Static captions | v1 ASS writer + libass burn (Unicode) | `test_wave8_v2parity` pixel differential |
| VCM ingest / placement | caller-supplied PNG frames; full-frame or native placement | `test_wave5_v2video`, `test_wave7_plan_to_slice` |
| Overlay windows | straight-alpha Pillow `normal` overlays over `[start, start+duration)` | `test_wave6_v2parity` |
| Cache | content-addressed (source SHA-256), canvas/duration validated, unique staging + atomic publish | `test_wave8_cache`, `test_wave5_v2video` |
| Cancel / cleanup | `Cancelled`; private per-render work dir; late cancel/failure removes encoder partials; no partial file ever published | `test_wave8_streaming` (cancel at frame 20), `test_wave5_v2video` |

## Crossfade clock (the Wave-7 defect, now fixed and pinned)

V1 used to trim the overlap tails (`ta`, `tb`) **and** pass
`offset = da - d` to `xfade`. Since `ta` starts at 0, that offset sits past
its end: still-image overlaps rendered as a hard cut and the B head frames
were dropped. Wave 8 passes `offset=0` over the trimmed windows and adds the
`|off0` cache-key marker so pre-fix segments can never be reused.

V1 clock with `offset=0`: overlap frame `k` shows `p = k/d` (frame 0 all A,
frame `d-1` = `(d-1)/d` toward B). The v2 slice now uses the same `k/d`
formula (previously `(k+1)/(d+1)`, which never hit an endpoint and drifted).
`test_wave8_xfade` asserts every overlap frame of a real V1 render against a
real v2 render (not just endpoints), and pins chained `A>B>C` folds.

V1 chained transitions: a fold now records the merged item's original right
boundary id, so the next transition (`B>C`) finds its left side and folds
instead of being silently dropped to a cut. `test_wave8_xfade` proves both
overlaps blend in one V1 export.

## Refused (typed, never faked)

- speed curves, float speed, `time.reverse`, `time.freeze`, speed on stills,
  speed/ramp on a VFR table (`UNSUPPORTED`, reason names the feature)
- non-crossfade transitions (wipe/slide/dip), crossfades without handles or
  with a positive duration on a `cut`
- blend modes other than `normal`; motion/masks/grade keys outside the
  still-stage numerics; HDR tonemap, deinterlace, Ken Burns
- karaoke/motion/partial-window captions; raw-dict duck/loudness policies;
  duck under a folded transition; audible VCM sides; VCM rotation/effects
- a source with no solo frames after head+tail overlaps (`SCHEMA`, instead of
  a late `RuntimeError`)

## Known limits (documented, not silently substituted)

- v2 static caption burning uses the configured system font stack. A project
  that relies on `font_attach` (project-attached font files) should render
  through v1; the slice does not stage those files.
- The v2 slice remains opt-in; v1 is still the delivery path.

## Known difference that remains intentional

V1 resamples mixed-rate sources with ffmpeg's `fps` filter (`round=near`),
while v2 uses exact floor mapping. Inputs are rational and tested; pixel
output on mixed-rate sources is not claimed byte-identical (the v2 subset
never claims V1 byte parity). Documented in `WAVE8_V2_PARITY.md` as well.

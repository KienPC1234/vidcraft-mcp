# Scene runtime contract (for `vidcraft-code-video` skill users)

Source of truth: `src/vidcraft/render/scene_runtime.py`
(`RENDERER_VERSION = "vidcraft-scene-runtime/1"`).
Executable proof: `tests/test_wave5_scene_runtime.py` (5 passed, real
Chromium: 3-scene O(1) random access, frame-driven motion, slot footage,
cache + invalidation, SCHEMA/UNSUPPORTED). Summary only; code wins.

## Entry points

- `render_composition_frame(composition, frame_index, render_context)` —
  one-shot deterministic evaluation of one global frame.
- `CompositionSession(composition, ctx)` — one staged page + one browser
  for O(1) random-access frames: `start()` once, `render_frame(i)` in any
  order/repetition, `close()`. `total_frames`, `cache_key` introspect the
  session.

## Timing authority

`codevideo/composition.py` owns timing (windows, nesting, cycles); the
runtime owns pixels. All scenes stage into ONE entry page as hidden
sections; `seek(frame)` shows the section covering that global frame and
reports the `(scene_id, local_frame)` address. `stage_composition` returns
the frame address table (`windows: [{start, dur, comp, scene, cues}]`).
Rendering frame N never requires frames 0..N-1.

## Layer mapping (no invented geometry — the model carries no x/y)

- `media` — full-frame `<img data-vc-slot="layer:<id>">`; bytes come from
  `ctx.media_frames` as data URIs (caller decodes, page lays out).
- `component` — server-rendered snippet from
  `codevideo.components` (XSS-escaped, deterministic).
- `precomp` — nested composition section, full-frame at the layer window
  (time-mapped 1:1 by `flatten`; opacity honored).
- `audio_cue` — no pixels; recorded in result metadata only.

Transitions are described (scene windows expose them) but not composited in
this still stage — the video path owns overlap blending. Unknown component
names and missing media are `SCHEMA`; stateful compositions stay
`UNSUPPORTED` via `flatten` (cycles/rejections propagate, never render).

## Frame-driven motion (no wall-clock timers)

`layer.params["motion"]` may carry `rotate_deg_per_frame` and/or
`translate_x_px_per_frame` (finite, bounded: |rot| <= 360, |tx| <= 4096).
The staged seek script applies
`transform: translateX(local*tx) rotate(local*rot)` as a pure function of
the local frame: deterministic, random-access, timer-free.

## Context and cache

`SceneRenderContext{fps_num, fps_den, seed, media_frames, library,
cache_dir, timeout_ms}`. Content signature `composition_cache_key`
covers composition + library + media bytes + fps + seed + renderer, so
changing code, fonts, media, timing, or effects invalidates. Optional
`cache_dir` serves validated per-frame PNG hits; the frame itself is
always returned.

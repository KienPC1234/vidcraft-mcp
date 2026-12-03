# Frame-fx backend note (for `vidcraft-code-video` skill users)

Source of truth: `src/vidcraft/render/vcm_frame_fx.py`
(`RENDERER_VERSION = "vidcraft-frame-fx/1"`).
Executable proof: `tests/test_wave5_frame_fx.py` (10 passed, architect
re-run green: custom Canvas effect + wipe on real frames, endpoints,
determinism, cache, typed rejections). Summary only; code wins.

## What it is

A standalone browser backend: one RGBA frame (effect) or two RGBA frames +
progress (transition) stage as `data:` URIs; an inline author script draws
them to a canvas under the strict contract
`window.VidCraftFx.render(progress)`; the managed-Chromium screenshot is
the output RGBA frame. `BrowserExecutor` owns every pixel; the
`allow_network=False` guard is inherited.

- `render_frame_effect(FrameEffectSpec{frame, author_js, progress, seed,
  timeout_ms, cpu_fallback})` — effect intensity frame.
- `render_frame_transition(FrameTransitionSpec{a, b, progress, author_js,
  ...})` — `progress` 0.0 = all A, 1.0 = all B.
- `cpu_effect_fallback` / `cpu_transition_fallback` — explicit escape hatch
  naming a real `fx.*` / `tx.*` registry id, honored only when the browser
  path is unavailable or fails. The result always reports `fallback_used`,
  so a CPU render is never silent.

## Pixel contract

Inputs/outputs are 8-bit straight-alpha RGBA in sRGB, row-major. Canvas 2D
composites in sRGB directly — multi-layer blending here is gamma-incorrect
by construction (same documented stance as `frame_ports`). Time is integer
project frames in a rational timebase; float seconds never cross this
boundary.

## Why roles still stay UNSUPPORTED

`ROLE_EXECUTORS` in `codevideo_render.py` still maps `effect` and
`transition` to `None`. This module is not wired to roles: no timeline op
routes through it, and the hybrid v1 path never calls it. Until that
wiring lands (with its own tests), `effect`/`transition` entrypoints keep
returning `UNSUPPORTED` — never render them wrong or advertise them.

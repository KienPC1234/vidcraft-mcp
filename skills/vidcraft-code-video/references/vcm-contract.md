# VCM contract quick reference (for `vidcraft-code-video` skill users)

Source of truth: `src/vidcraft/codevideo/manifest.py` (`Role` enum) and
`src/vidcraft/render/codevideo_render.py` (`ROLE_EXECUTORS`, `supported_roles()`,
`role_capability()`). This file is a summary; on conflict the code wins.

## Roles

| Role | Executor | Honest status |
|---|---|---|
| `scene` | browser | renders |
| `video_source` | browser | renders |
| `overlay` | browser | renders (transparent module output composited) |
| `title` | browser | renders |
| `generator` | browser | renders |
| `composition` | browser | renders |
| `audio_visualizer` | browser | renders |
| `effect` | frame-fx | renders — exactly one bound `video_frame` input; straight-alpha sRGB in, opaque H.264 out (H3 path) |
| `transition` | frame-fx | renders — exactly two bound `video_frame` inputs in manifest order (A/B mix 0→1 across the clip); cross-clip transitions stay `UNSUPPORTED` (follow-up) |

`effect`/`transition` render through the H3 frame-input pipeline
(`render/vcm_frame_fx.py` + `prepare_codevideo_project`). Binding, port
count, canvas, trust, and sandbox rules are enforced with typed errors —
see `references/frame-fx.md`. Advertise them only with these requirements.

## Composition example (multi-entry shape, single package)

```json
{
  "format": "vcm-manifest/1",
  "entrypoints": [
    {"name": "main", "role": "scene", "source": "src/main.tsx",
     "canvas": {"width": 1920, "height": 1080},
     "ports": {"headline": {"type": "text"}}}
  ]
}
```

Port types: `video_frame`, `frame_sequence`, `mask_frame` (media bindings,
project assets only) and `text`, `scalar`, `vector2`, `color`,
`signal_track`, `audio_samples` (plain JSON props). Media bindings are
rejected as `UNSUPPORTED` on the hybrid v1 path — overlays composite
transparent module output only.

## Hard limits to remember

- Trust gate: only sha-256-approved packages render (`VCM_UNTRUSTED` otherwise).
- Toolchain: Node + esbuild for build; Playwright managed Chromium for render.
- Video-slot `src_in` trimming is not applied — bind pre-trimmed assets.
- No network at render; no implicit downloads; no lifecycle scripts.
- VCM clips: no effects, no transitions, no speed curves (preflight blocks).

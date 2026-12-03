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
| `effect` | none | `UNSUPPORTED` — needs frame-input backend (not wired) |
| `transition` | none | `UNSUPPORTED` — needs A/B frame backend (not wired) |

`effect`/`transition` stay `UNSUPPORTED` even though a standalone frame
backend exists (`render/vcm_frame_fx.py`: `render_frame_effect` /
`render_frame_transition` over RGBA bytes with an explicit `cpu_fallback`
escape hatch). `ROLE_EXECUTORS` still maps both roles to `None` by design —
see `references/frame-fx.md`. Never advertise them.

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

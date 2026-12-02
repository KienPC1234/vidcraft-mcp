# VCM contract quick reference (for `vidcraft-code-video` skill users)

Source of truth: `src/vidcraft/codevideo/manifest.py` (`Role` enum) and
`src/vidcraft/render/codevideo_render.py` (`ROLE_EXECUTORS`, `supported_roles()`,
`role_capability()`). This file is a summary; on conflict the code wins.

## Roles

| Role | Executor | Honest status |
|---|---|---|
| `scene` | browser | renders |
| `overlay` | browser | renders (transparent module output composited) |
| `title` | browser | renders |
| `generator` | browser | renders |
| `composition` | browser | renders |
| `audio_visualizer` | browser | renders |
| `effect` | none | `UNSUPPORTED` — needs frame-input backend (not implemented) |
| `transition` | none | `UNSUPPORTED` — needs A/B frame backend (not implemented) |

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
`signal_track`, `audio_samples` (plain JSON props).

## Hard limits to remember

- Trust gate: only sha-256-approved packages render (`VCM_UNTRUSTED` otherwise).
- Toolchain: Node + esbuild for build; Playwright managed Chromium for render.
- Video-slot `src_in` trimming is not applied — bind pre-trimmed assets.
- No network at render; no implicit downloads; no lifecycle scripts.

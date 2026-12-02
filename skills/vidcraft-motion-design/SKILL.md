---
name: vidcraft-motion-design
description: Motion design in VIDCraft - keyframes, transitions, kinetic typography, overlays, nested sequences.
---

# VIDCraft Motion Design

Use for animated movement: clip motion, transitions, animated titles and
infographics, picture-in-picture layouts, split screens.

## Tool map

| Goal | Tool | Notes |
|---|---|---|
| Animate transform/opacity | `timeline_patch` (`motion_add`, speed curves) | Integer frames, rational timebase |
| Transitions | `timeline_patch` (transition ops) | Only catalog `status: tested` transitions |
| Code-driven graphics | `codevideo` | `overlay`/`title` roles; see `vidcraft-code-video` |
| Nested timing | `timeline_get`, `timeline_patch` | Nested sequences preserve timing |
| Verify motion | `render_preview`, `render_storyboard` | Check timing before export |

## Rules

1. Frames are integers in the project timebase (`fps_num`/`fps_den`,
   supports 30000/1001). Never author motion in float seconds.
2. V1/V2 parity: `transition` is an overlap window (`out = A + xfade + B`),
   never a concat; do not fake an unsupported transition with a fade.
3. VCM `effect`/`transition` roles are unimplemented — HTML overlays are
   compositing, not frame effects. Say which one the design uses.
4. Cache keys include every dependency: changing code, fonts, media, timing
   or effects invalidates; never reuse a stale preview as proof.
5. Every new motion op needs validation ranges + rollback coverage; test on
   24/25/30/30000-1001/60 fps fixtures where relevant.

## Quality check

- Frame count, duration, transition timing, alpha edges, caption sync.

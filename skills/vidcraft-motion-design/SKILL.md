---
name: vidcraft-motion-design
description: Motion design in VIDCraft - keyframes, transitions, kinetic typography, overlays, nested sequences.
---

# VIDCraft Motion Design

Use for animated movement: clip motion, transitions, animated titles and
infographics, picture-in-picture layouts, split screens.

## Tool map (real MCP tools only)

| Goal | Tool | Notes |
|---|---|---|
| Animate transform/opacity | `timeline_patch` (`motion_add`, speed curves) | Integer frames, rational timebase |
| Transitions | `timeline_patch` (transition ops) | Only catalog `status: tested` transitions |
| Code-driven graphics | `codevideo` | `overlay`/`title` roles; see `vidcraft-code-video` |
| Hybrid overlays + PiP | `timeline_patch` (add_vcm_clip, set_layout) | See `references/hybrid-workflow.md` in `vidcraft-code-video` |
| Nested timing | `timeline_get`, `timeline_patch` | Nested sequences preserve timing |
| Verify motion | `render_preview`, `render_storyboard` | Check timing before export |

## Rules

1. Frames are integers in the project timebase (`fps_num`/`fps_den`,
   supports 30000/1001). Never author motion in float seconds.
2. All browser motion is seek-driven: `window.VidCraft.seek(frame)` is the
   only clock. No `setTimeout`/`setInterval`/`requestAnimationFrame`
   animation, no wall-clock timers — every frame must be a pure function
   of its (global or local) frame number, random-access in any order.
3. Frame-driven motion primitive: layer `motion` params
   (`rotate_deg_per_frame`, `translate_x_px_per_frame`, finite and bounded)
   compose as `translateX(local*tx) rotate(local*rot)`. Keep per-frame
   deltas inside adapter bounds; out-of-range values are `SCHEMA`.
4. V1/V2 parity: `transition` is an overlap window (`out = A + xfade + B`),
   never a concat; do not fake an unsupported transition with a fade.
5. VCM `effect`/`transition` roles are unimplemented — HTML overlays are
   compositing, not frame effects. Say which one the design uses.
6. Cache keys include every dependency: changing code, fonts, media, timing
   or effects invalidates; never reuse a stale preview as proof.
7. Every new motion op needs validation ranges + rollback coverage; test on
   24/25/30/30000-1001/60 fps fixtures where relevant.

## Recovery

- `UNSUPPORTED` (VCM effect/transition role, stateful composition, speed or
  effects on a VCM clip, partial-window overlay): redesign with an
  `overlay`-role clip + host-side `motion_add`/transition ops, or cut.
- `VCM_FRAME_RANGE` (clip maps outside the module duration): trim the clip,
  lower `src_in`, or rebuild the module longer.
- Frozen overlay starting past frame 0 on old builds: re-render — the v1
  backend now offsets the secondary clock (`setpts`); video overlays from
  nonzero starts are regression-tested.

## Quality check

- Frame count, duration, transition timing, alpha edges, caption sync.
